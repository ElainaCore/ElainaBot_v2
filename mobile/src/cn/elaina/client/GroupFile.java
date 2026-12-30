package cn.elaina.client;

import android.content.ContentResolver;
import android.content.Intent;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.webkit.MimeTypeMap;

import org.json.JSONObject;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;

/** A user-selected QQ attachment, saved through the Android document picker. */
final class GroupFile {
    static final int REQUEST = 82;
    private final URL url;
    private final String filename;
    private final long size;

    GroupFile(JSONObject file) throws Exception {
        url = checked(new URL(file.getString("url")));
        String name = file.optString("filename").replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}\\u202a-\\u202e\\u2066-\\u2069]", "_").trim();
        filename = name.isEmpty() || name.matches("\\.+") ? "群文件" : name;
        size = file.optLong("size", -1);
    }

    private static URL checked(URL url) throws IOException {
        String value = url.toString();
        if (!"https".equals(url.getProtocol()) || url.getUserInfo()!=null || url.getPort()!=-1 ||
                value.length()>8192 || value.contains("\\") || !MainActivity.imageHost(url.getHost()))
            throw new IOException("Invalid group file URL");
        return url;
    }

    Intent saveAs() {
        String ext = filename.substring(filename.lastIndexOf('.')+1).toLowerCase(Locale.ROOT);
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        return new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(mime == null ? "application/octet-stream" : mime).putExtra(Intent.EXTRA_TITLE,filename);
    }

    void save(ContentResolver resolver, Uri target) throws IOException {
        URL next = url;
        for (int redirects=0; redirects<=4; redirects++) {
            HttpURLConnection conn = (HttpURLConnection)next.openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setUseCaches(false);
            conn.setConnectTimeout(10000);
            conn.setReadTimeout(30000);
            conn.setRequestProperty("Accept-Encoding","identity");
            try {
                int status=conn.getResponseCode();
                if (status==301 || status==302 || status==303 || status==307 || status==308) {
                    String location=conn.getHeaderField("Location");
                    if (location==null) throw new IOException();
                    next=checked(new URL(next,location));
                    continue;
                }
                long length=conn.getContentLengthLong();
                if (status!=200 || (size>=0 && length>=0 && size!=length)) throw new IOException();
                try (InputStream in=conn.getInputStream()) {
                    write(resolver,target,in,size>=0 ? size : length);
                }
                return;
            } finally { conn.disconnect(); }
        }
        throw new IOException("Too many redirects");
    }

    static void write(ContentResolver resolver, Uri target, InputStream in, long expected) throws IOException {
        ParcelFileDescriptor fd=resolver.openFileDescriptor(target,"wt");
        if (fd==null) throw new IOException();
        try (ParcelFileDescriptor.AutoCloseOutputStream out=new ParcelFileDescriptor.AutoCloseOutputStream(fd)) {
            try {
                copy(in,out,expected);
            } catch (IOException error) {
                // Clear incomplete local files and notify providers that accept streamed writes.
                try { out.getChannel().truncate(0); } catch (IOException ignored) { }
                fd.closeWithError("Incomplete group file");
                throw error;
            }
        }
    }

    private static void copy(InputStream in, OutputStream out, long expected) throws IOException {
        byte[] buffer = new byte[65536];
        long count=0;
        int n;
        while ((n=in.read(buffer))!=-1) {
            count+=n;
            if (Thread.currentThread().isInterrupted() || (expected>=0 && count>expected)) throw new IOException();
            out.write(buffer,0,n);
        }
        if (expected>=0 && count!=expected) throw new IOException("Incomplete group file");
    }
}
