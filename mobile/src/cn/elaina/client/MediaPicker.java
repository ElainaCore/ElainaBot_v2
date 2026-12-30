package cn.elaina.client;

import android.app.Activity;
import android.content.ClipData;
import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ImageDecoder;
import android.graphics.PorterDuff;
import android.net.Uri;
import android.os.Build;
import android.os.ParcelFileDescriptor;
import android.util.Base64;
import android.provider.MediaStore;
import android.provider.OpenableColumns;

import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.IOException;
import java.io.InputStream;
import java.util.UUID;

/** The system camera only gets a temporary grant for the current output file. */
public final class MediaPicker extends ContentProvider {
    static final int REQUEST = 81;
    private static final int MAX_MIB = 20;
    static final int MAX_BYTES = MAX_MIB * 1024 * 1024;
    static final String SIZE_ERROR = "单个附件不能超过 " + MAX_MIB + " MB";
    static final class TooLarge extends Exception {}
    private static final String AUTHORITY = "cn.elaina.client.camera";
    private static final int GRANTS = Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION;
    private static volatile Uri output;
    private static String ticket;
    private static Uri selected;

    static synchronized String issue(Uri uri) {
        ticket = UUID.randomUUID().toString();
        selected = uri;
        return ticket;
    }

    static synchronized Uri take(String token) {
        if (!token.equals(ticket)) return null;
        Uri file = selected;
        selected = null;
        ticket = null;
        return file;
    }

    static String name(Context ctx, Uri uri) {
        try (Cursor cursor = ctx.getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME},
                null, null, null)) {
            if (cursor != null && cursor.moveToFirst() && cursor.getString(0) != null) return cursor.getString(0);
        }
        return "附件";
    }
    // Only a bounded thumbnail goes to the shell. Uploads still use the original file.
    static String thumbnail(Context ctx, Uri uri) {
        Bitmap bitmap = null;
        try {
            if (Build.VERSION.SDK_INT>=28) {
                bitmap = ImageDecoder.decodeBitmap(ImageDecoder.createSource(ctx.getContentResolver(),uri),
                    (decoder,info,source) -> {
                        int w=info.getSize().getWidth(), h=info.getSize().getHeight();
                        float scale = Math.min(1f,512f/Math.max(w,h));
                        decoder.setTargetSize(Math.max(1,Math.round(w*scale)),Math.max(1,Math.round(h*scale)));
                        decoder.setAllocator(ImageDecoder.ALLOCATOR_SOFTWARE);
                        decoder.setMutableRequired(true);
                    });
            } else {
                BitmapFactory.Options opts = new BitmapFactory.Options();
                opts.inJustDecodeBounds = true;
                try (InputStream in=ctx.getContentResolver().openInputStream(uri)) {
                    BitmapFactory.decodeStream(in,null,opts);
                }
                if (opts.outWidth<1 || opts.outHeight<1) return null;
                opts.inJustDecodeBounds=false;
                opts.inMutable=true;
                opts.inSampleSize=1;
                while (Math.max(opts.outWidth,opts.outHeight)/opts.inSampleSize>640) opts.inSampleSize*=2;
                try (InputStream in=ctx.getContentResolver().openInputStream(uri)) {
                    bitmap=BitmapFactory.decodeStream(in,null,opts);
                }
            }
            if (bitmap!=null && bitmap.hasAlpha())
                new Canvas(bitmap).drawColor(Color.WHITE,PorterDuff.Mode.DST_OVER);
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            if (bitmap!=null && bitmap.compress(Bitmap.CompressFormat.JPEG,82,bytes))
                return Base64.encodeToString(bytes.toByteArray(),Base64.NO_WRAP);
        } catch (IOException | RuntimeException ignored) {
            // An unsupported format can still be uploaded.
        } finally { if (bitmap!=null) bitmap.recycle(); }
        return null;
    }
    static final class Picker {
        private Uri capture;
        void start(Activity screen, String kind) throws IOException {
            capture = null;
            Intent intent;
            if ("camera".equals(kind)) {
                File photo = new File(screen.getCacheDir(),"capture.jpg");
                if (photo.exists() && !photo.delete()) throw new IOException();
                output = capture = Uri.parse("content://" + AUTHORITY + "/" + UUID.randomUUID() + ".jpg");
                intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
                intent.putExtra(MediaStore.EXTRA_OUTPUT, capture);
                intent.setClipData(ClipData.newRawUri("photo", capture));
                intent.addFlags(GRANTS);
            } else if ("record".equals(kind)) {
                intent = new Intent(MediaStore.Audio.Media.RECORD_SOUND_ACTION);
            } else {
                intent = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE);
                switch (kind) {
                    case "audio": intent.setType("audio/*"); break;
                    case "gallery":
                        intent.setType("*/*");
                        intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"image/*","video/*"});
                        break;
                    case "image": intent.setType("image/*"); break;
                    case "video": intent.setType("video/*"); break;
                    case "file": intent.setType("*/*"); break;
                    default: throw new IllegalArgumentException();
                }
            }
            screen.startActivityForResult(intent, REQUEST);
        }
        JSONObject complete(Activity screen, int result, Intent data) throws Exception {
            if (capture != null) screen.revokeUriPermission(capture, GRANTS);
            if (result != Activity.RESULT_OK) return null;
            Uri uri = capture != null ? capture : data == null ? null : data.getData();
            if (uri == null || !"content".equals(uri.getScheme()) ||
                    (capture == null && AUTHORITY.equals(uri.getAuthority()))) return null;
            try (Cursor c = screen.getContentResolver().query(uri,new String[]{OpenableColumns.SIZE},null,null,null)) {
                if (c != null && c.moveToFirst() && c.getLong(0) > MAX_BYTES)
                    throw new TooLarge();
            }
            String type = screen.getContentResolver().getType(uri);
            String filename = name(screen, uri);
            boolean image = type!=null && type.startsWith("image/") ||
                    filename.matches("(?i).*\\.(png|gif|jpe?g|webp|heic|heif|bmp)$");
            return new JSONObject().put("name",filename).put("token",issue(uri))
                    .put("preview",image ? thumbnail(screen,uri) : null)
                    .put("mime",type == null ? "" : type);
        }
    }

    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri uri) { return "image/jpeg"; }

    @Override public ParcelFileDescriptor openFile(Uri uri,String mode) throws FileNotFoundException {
        if (!uri.equals(output)) throw new FileNotFoundException();
        return ParcelFileDescriptor.open(new File(getContext().getCacheDir(),"capture.jpg"),
                ParcelFileDescriptor.parseMode(mode));
    }
    @Override public Cursor query(Uri uri, String[] columns, String selection, String[] args, String order) {
        if (!uri.equals(output)) return null;
        if (columns == null) columns = new String[]{OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE};
        MatrixCursor result = new MatrixCursor(columns);
        MatrixCursor.RowBuilder row = result.newRow();
        for (String column : columns) {
            if (OpenableColumns.DISPLAY_NAME.equals(column)) row.add("photo.jpg");
            else if (OpenableColumns.SIZE.equals(column)) row.add(new File(getContext().getCacheDir(),"capture.jpg").length());
            else row.add(null);
        }
        return result;
    }
    @Override public int delete(Uri uri,String where,String[] args) { return 0; }
    @Override public Uri insert(Uri uri,ContentValues values) { return null; }
    @Override public int update(Uri uri,ContentValues values,String where,String[] args) { return 0; }
}
