package cn.elaina.client;

import android.media.AudioAttributes;
import android.media.MediaDataSource;
import android.media.MediaPlayer;
import android.os.Handler;
import android.os.Looper;
import android.webkit.WebView;

import org.json.JSONObject;

import java.util.UUID;
import java.util.concurrent.Executor;

/** Original phone recordings use Android's codecs. Only real SILK goes to the offline decoder. */
final class VoicePlayer {
    private final WebView view;
    private final SiteClient client;
    private final Executor workers;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private MediaPlayer player;
    private int active;
    private volatile Clip silk;

    VoicePlayer(WebView view, SiteClient client, Executor workers) {
        this.view = view;
        this.client = client;
        this.workers = workers;
    }

    private static final class Clip extends MediaDataSource {
        final byte[] bytes;
        final String path = "/voice/" + UUID.randomUUID();
        Clip(byte[] bytes) { this.bytes = bytes; }
        @Override public long getSize() { return bytes.length; }
        @Override public int readAt(long position, byte[] buffer, int offset, int size) {
            if (position < 0 || position >= bytes.length) return -1;
            int n = Math.min(size, bytes.length - (int)position);
            System.arraycopy(bytes,(int)position,buffer,offset,n);
            return n;
        }
        @Override public void close() {}
        boolean isSilk() {
            int offset = bytes[0] == 2 ? 1 : 0;
            String header = "#!SILK_V3";
            if (bytes.length <= offset + header.length()) return false;
            for (int i=0; i<header.length(); i++) if (bytes[offset+i]!=header.charAt(i)) return false;
            return true;
        }
    }

    byte[] decoderInput(String path) {
        Clip clip = silk;
        return clip != null && clip.path.equals(path) ? clip.bytes : null;
    }

    void play(int ticket, String site, String source) {
        stop();
        if (ticket<=0) return;
        active = ticket;
        workers.execute(() -> {
            byte[] data = null;
            try { data = client.voice(site,source); } catch (Exception ignored) {}
            final Clip clip = data==null || data.length==0 ? null : new Clip(data);
            ui.post(() -> {
                if (ticket!=active) return;
                if (clip==null) finish("missing");
                else if (clip.isSilk()) {
                    silk = clip;
                    event("silk",clip.path);
                } else start(clip);
            });
        });
    }

    private void start(Clip clip) {
        try {
            player = new MediaPlayer();
            player.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build());
            player.setOnErrorListener((p,what,extra) -> {
                if (p==player) finish("error");
                return true;
            });
            player.setOnCompletionListener(p -> { if (p==player) finish("ended"); });
            player.setOnPreparedListener(p -> {
                if (p!=player) return;
                try {
                    p.start();
                    event("playing",String.valueOf(p.getDuration()));
                } catch (IllegalStateException e) { finish("error"); }
            });
            player.setDataSource(clip);
            player.prepareAsync();
        } catch (RuntimeException e) { finish("error"); }
    }

    private void event(String state, String value) {
        view.evaluateJavascript("window.ElainaVoice && ElainaVoice.event("+active+",'"+state+"',"+JSONObject.quote(value)+")",null);
    }

    private void finish(String state) {
        event(state,"");
        stop();
    }

    void stop() {
        active = 0;
        silk = null;
        if (player!=null) {
            player.release();
            player = null;
        }
    }
}
