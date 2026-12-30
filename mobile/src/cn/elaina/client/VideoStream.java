package cn.elaina.client;

import android.webkit.WebResourceResponse;
import java.io.ByteArrayInputStream;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.util.HashMap;
import java.util.Map;

/** Always expose video bytes, never station cookies, redirects or executable content. */
final class VideoStream {
    private static WebResourceResponse response(InputStream body, long size, String range) {
        Map<String,String> headers = new HashMap<>();
        headers.put("Cache-Control","no-store");
        headers.put("X-Content-Type-Options","nosniff");
        headers.put("Accept-Ranges","bytes");
        if (size>=0) headers.put("Content-Length",Long.toString(size));
        if (range!=null) headers.put("Content-Range",range);
        return new WebResourceResponse("video/mp4",null,range==null ? 200 : 206,
                range==null ? "OK" : "Partial Content",headers,body);
    }

    static WebResourceResponse station(HttpURLConnection c, int status) throws IOException {
        String range = status==206 ? c.getHeaderField("Content-Range") : null;
        if (status==206 && (range==null || !range.matches("bytes [0-9]+-[0-9]+/[0-9]+")))
            throw new IOException("Missing video range");
        // The WebView closes the stream when the user seeks or dismisses the player.
        return response(new FilterInputStream(c.getInputStream()) {
            @Override public void close() throws IOException {
                try { super.close(); } finally { c.disconnect(); }
            }
        },c.getContentLengthLong(),range);
    }

    static WebResourceResponse preview(byte[] bytes, String range) {
        if (bytes==null) return null;
        if (range==null) return response(new ByteArrayInputStream(bytes),bytes.length,null);
        int dash=range.indexOf('-');
        long start=Long.parseLong(range.substring(6,dash)), end=bytes.length-1;
        if (dash+1<range.length()) end=Math.min(end,Long.parseLong(range.substring(dash+1)));
        if (start>end) return null;
        int length=(int)(end-start+1);
        return response(new ByteArrayInputStream(bytes,(int)start,length),length,
                "bytes "+start+"-"+end+"/"+bytes.length);
    }
}
