package com.khodar.prices;

import android.app.Activity;
import android.content.ContentValues;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.MediaStore;
import android.util.Base64;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import androidx.webkit.WebViewAssetLoader;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;
import androidx.core.content.FileProvider;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.io.ByteArrayOutputStream;
import org.json.JSONObject;
import android.content.ClipboardManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import com.google.mlkit.vision.common.InputImage;
import com.google.mlkit.vision.segmentation.subject.SubjectSegmentation;
import com.google.mlkit.vision.segmentation.subject.SubjectSegmenter;
import com.google.mlkit.vision.segmentation.subject.SubjectSegmenterOptions;
import org.json.JSONArray;
import android.content.ClipData;

public class MainActivity extends Activity {
    private WebView web;
    private ValueCallback<Uri[]> fileCb;
    private static final int PICK = 42;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        // Serve assets from a real https origin so the canvas can be exported (no "tainted canvas")
        final WebViewAssetLoader loader = new WebViewAssetLoader.Builder()
                .addPathHandler("/assets/", new WebViewAssetLoader.AssetsPathHandler(this)).build();
        web.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
                return loader.shouldInterceptRequest(req.getUrl());
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams params) {
                if (fileCb != null) fileCb.onReceiveValue(null);
                fileCb = cb;
                Intent i = new Intent(Intent.ACTION_GET_CONTENT);
                i.addCategory(Intent.CATEGORY_OPENABLE);
                i.setType("image/*");
                try { startActivityForResult(Intent.createChooser(i, "اختر صورة"), PICK); }
                catch (Exception e) { fileCb = null; return false; }
                return true;
            }
        });
        web.addJavascriptInterface(new Bridge(), "Android");
        setContentView(web);
        web.loadUrl("https://appassets.androidplatform.net/assets/index.html");
    }

    private static byte[] decode(String dataUrl) {
        return Base64.decode(dataUrl.substring(dataUrl.indexOf(',') + 1), Base64.DEFAULT);
    }

    private void bgDone(String id, String data) {
        final String js = "window.__bgDone(" + JSONObject.quote(id) + "," + (data == null ? "null" : JSONObject.quote(data)) + ")";
        runOnUiThread(() -> web.evaluateJavascript(js, null));
    }

    private void toast(final String msg) {
        runOnUiThread(() -> Toast.makeText(MainActivity.this, msg, Toast.LENGTH_SHORT).show());
    }

    class Bridge {
        @JavascriptInterface
        public void shareImage(String dataUrl) {
            try {
                File dir = new File(getCacheDir(), "images");
                dir.mkdirs();
                File f = new File(dir, "prices.png");
                try (FileOutputStream o = new FileOutputStream(f)) { o.write(decode(dataUrl)); }
                final Uri uri = FileProvider.getUriForFile(MainActivity.this, getPackageName() + ".fileprovider", f);
                runOnUiThread(() -> {
                    Intent i = new Intent(Intent.ACTION_SEND);
                    i.setType("image/png");
                    i.putExtra(Intent.EXTRA_STREAM, uri);
                    i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    startActivity(Intent.createChooser(i, "شارك التصميم"));
                });
            } catch (Exception e) {
                toast("تعذرت المشاركة: " + e.getMessage());
            }
        }

        @JavascriptInterface
        public void saveImage(String dataUrl) {
            if (Build.VERSION.SDK_INT < 29) { shareImage(dataUrl); return; }
            try {
                ContentValues v = new ContentValues();
                v.put(MediaStore.Images.Media.DISPLAY_NAME, "prices_" + System.currentTimeMillis() + ".png");
                v.put(MediaStore.Images.Media.MIME_TYPE, "image/png");
                v.put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/KhodarPrices");
                Uri uri = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, v);
                try (OutputStream o = getContentResolver().openOutputStream(uri)) { o.write(decode(dataUrl)); }
                toast("تم الحفظ في الصور");
            } catch (Exception e) {
                toast("تعذر الحفظ: " + e.getMessage());
            }
        }
        @JavascriptInterface
        public void copyText(String text) {
            runOnUiThread(() -> {
                ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                if (cm != null) cm.setPrimaryClip(ClipData.newPlainText("caption", text));
            });
        }

        /** Share the images and put the caption on the clipboard (Facebook ignores text from other apps). */
        @JavascriptInterface
        public void shareImagesWithText(String json, String text) {
            copyText(text);
            toast("تم نسخ نص المنشور — الصقه بالمنشور");
            shareImages(json, text);
        }

        @JavascriptInterface
        public void shareImages(String json) { shareImages(json, null); }

        /** Cut the subject out of a photo on the device (ML Kit subject segmentation). Result -> window.__bgDone(id, pngDataUrl|null) */
        @JavascriptInterface
        public void removeBackground(final String id, String dataUrl) {
            try {
                byte[] bytes = decode(dataUrl);
                Bitmap bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.length);
                if (bmp == null) { bgDone(id, null); return; }
                final SubjectSegmenter seg = SubjectSegmentation.getClient(
                        new SubjectSegmenterOptions.Builder().enableForegroundBitmap().build());
                seg.process(InputImage.fromBitmap(bmp, 0))
                        .addOnSuccessListener(result -> {
                            Bitmap fg = result.getForegroundBitmap();
                            if (fg == null) { bgDone(id, null); seg.close(); return; }
                            ByteArrayOutputStream out = new ByteArrayOutputStream();
                            fg.compress(Bitmap.CompressFormat.PNG, 100, out);
                            bgDone(id, "data:image/png;base64," + Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP));
                            seg.close();
                        })
                        .addOnFailureListener(e -> { bgDone(id, null); seg.close(); });
            } catch (Throwable e) {
                bgDone(id, null);
            }
        }

        private void shareImages(String json, String text) {
            try {
                JSONArray arr = new JSONArray(json);
                File dir = new File(getCacheDir(), "images");
                dir.mkdirs();
                final ArrayList<Uri> uris = new ArrayList<>();
                for (int k = 0; k < arr.length(); k++) {
                    File f = new File(dir, "prices_" + (k + 1) + ".png");
                    try (FileOutputStream o = new FileOutputStream(f)) { o.write(decode(arr.getString(k))); }
                    uris.add(FileProvider.getUriForFile(MainActivity.this, getPackageName() + ".fileprovider", f));
                }
                runOnUiThread(() -> {
                    Intent i;
                    if (uris.size() == 1) {
                        i = new Intent(Intent.ACTION_SEND);
                        i.putExtra(Intent.EXTRA_STREAM, uris.get(0));
                    } else {
                        i = new Intent(Intent.ACTION_SEND_MULTIPLE);
                        i.putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris);
                    }
                    ClipData clip = ClipData.newRawUri("", uris.get(0));
                    for (int k = 1; k < uris.size(); k++) clip.addItem(new ClipData.Item(uris.get(k)));
                    i.setClipData(clip);
                    i.setType("image/png");
                    if (text != null) i.putExtra(Intent.EXTRA_TEXT, text);   // WhatsApp & others use it
                    i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    startActivity(Intent.createChooser(i, "شارك التصاميم"));
                });
            } catch (Exception e) {
                toast("تعذرت المشاركة: " + e.getMessage());
            }
        }

        @JavascriptInterface
        public void saveImages(String json) {
            try {
                JSONArray arr = new JSONArray(json);
                if (Build.VERSION.SDK_INT < 29) { shareImages(json); return; }
                long ts = System.currentTimeMillis();
                for (int k = 0; k < arr.length(); k++) {
                    ContentValues v = new ContentValues();
                    v.put(MediaStore.Images.Media.DISPLAY_NAME, "prices_" + ts + "_" + (k + 1) + ".png");
                    v.put(MediaStore.Images.Media.MIME_TYPE, "image/png");
                    v.put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/KhodarPrices");
                    Uri uri = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, v);
                    try (OutputStream o = getContentResolver().openOutputStream(uri)) { o.write(decode(arr.getString(k))); }
                }
                toast("تم حفظ " + arr.length() + " صور في الصور");
            } catch (Exception e) {
                toast("تعذر الحفظ: " + e.getMessage());
            }
        }
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == PICK && fileCb != null) {
            Uri[] r = null;
            if (res == RESULT_OK && data != null && data.getData() != null) r = new Uri[]{ data.getData() };
            fileCb.onReceiveValue(r);
            fileCb = null;
        }
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack(); else super.onBackPressed();
    }
}
