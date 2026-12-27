package com.youssefai.phone;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.view.Gravity;
import android.view.View;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * The phone's window onto the real agent.
 *
 * Nothing here is the agent: the agent is app/ running on the embedded CPython in
 * this process. This activity unpacks the interpreter and the app into the app's
 * private storage the first time, starts it, waits for it to answer on loopback,
 * and shows its own UI in a WebView.
 *
 * The weights are not in the APK. The app starts without them, says so in Arabic,
 * and offers to import one: a .gguf is copied into the app's own models folder,
 * checked for the GGUF magic, written to a temporary name and renamed only when it
 * is complete, so a copy that is interrupted never leaves a half model behind.
 */
public class MainActivity extends Activity {
    private static final int PORT = 8731;
    private static final int PICK_MODEL = 42;
    private static final long GGUF_MIN_BYTES = 1L * 1024 * 1024;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private WebView web;
    private TextView banner;
    private Button choose;
    private boolean loaded = false;
    private volatile boolean copying = false;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);

        banner = new TextView(this);
        banner.setText("بحمّل المحرك…");
        banner.setGravity(Gravity.CENTER);
        banner.setPadding(24, 20, 24, 12);
        banner.setTextSize(14f);
        banner.setTextDirection(View.TEXT_DIRECTION_RTL);
        root.addView(banner, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        choose = new Button(this);
        choose.setText("اختار موديل");
        choose.setTextDirection(View.TEXT_DIRECTION_RTL);
        choose.setVisibility(View.GONE);
        choose.setOnClickListener(v -> showModels());
        root.addView(choose, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        web = new WebView(this);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        web.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        web.setWebViewClient(new WebViewClient());
        root.addView(web, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        setContentView(root);
        new Thread(this::boot, "phone-boot").start();
    }

    // ------------------------------------------------------------------ boot
    private void boot() {
        File home = new File(getFilesDir(), "python");
        File script = new File(home, "profile/bootstrap.py");
        try {
            if (!script.exists()) {
                say("بفكّ بايثون والتطبيق…");
                unpack("pyroot.zip", home);
                unpackLibs(home);
            }
            clearPartialCopies(home);
            say("بشغّل الوكيل…");
            int code = PyBridge.start(home.getAbsolutePath(), script.getAbsolutePath(),
                    new File(getFilesDir(), "python.log").getAbsolutePath());
            if (code != 0) {
                fail("التشغيل فشل", PyBridge.lastError());
                return;
            }
        } catch (Throwable problem) {
            fail("فشل التحضير", String.valueOf(problem));
            return;
        }

        for (int attempt = 0; attempt < 240; attempt++) {
            if (healthy()) {
                openApp();
                return;
            }
            sleep(500);
        }
        fail("الوكيل ماردّش على 127.0.0.1:" + PORT, tailOfLog());
    }

    private boolean healthy() {
        try {
            java.net.HttpURLConnection connection = (java.net.HttpURLConnection) new java.net.URL(
                    "http://127.0.0.1:" + PORT + "/api/health").openConnection();
            connection.setConnectTimeout(1500);
            connection.setReadTimeout(1500);
            int code = connection.getResponseCode();
            connection.disconnect();
            return code == 200;
        } catch (IOException notYet) {
            return false;
        }
    }

    private void openApp() {
        runOnUiThread(() -> {
            web.loadUrl("http://127.0.0.1:" + PORT + "/");
            loaded = true;
        });
        while (true) {
            JSONObject status = status();
            if (status != null) {
                show(status);
            }
            sleep(3000);
        }
    }

    private JSONObject status() {
        try {
            java.net.HttpURLConnection connection = (java.net.HttpURLConnection) new java.net.URL(
                    "http://127.0.0.1:" + PORT + "/phone/status").openConnection();
            connection.setConnectTimeout(2000);
            connection.setReadTimeout(2000);
            if (connection.getResponseCode() != 200) {
                return null;
            }
            InputStream body = connection.getInputStream();
            java.util.Scanner scanner = new java.util.Scanner(body, "UTF-8").useDelimiter("\\A");
            String text = scanner.hasNext() ? scanner.next() : "{}";
            connection.disconnect();
            return new JSONObject(text);
        } catch (Exception problem) {
            return null;
        }
    }

    /** The model, whether it is loaded, and the speed the backend measured. */
    private void show(JSONObject json) {
        if (copying) {
            return;
        }
        String model = json.optString("model_name", "");
        boolean installed = json.optBoolean("installed", false);
        boolean ready = json.optBoolean("loaded", false);
        double speed = json.optDouble("tokens_per_second", 0.0);
        runOnUiThread(() -> {
            if (!installed) {
                banner.setText("مفيش موديل متسطّب. التطبيق شغال بس مش هيعرف يرد غير لما تضيف موديل (.gguf).");
                choose.setVisibility(View.VISIBLE);
                choose.setText("اختار موديل من الفون");
                return;
            }
            choose.setVisibility(View.VISIBLE);
            choose.setText("تغيير الموديل");
            String line = "الموديل: " + model + " · " + (ready ? "جاهز" : "بيتحمّل");
            if (speed > 0) {
                line += " · السرعة: " + speed + " توكن/ثانية";
            }
            banner.setText(line);
        });
    }

    // ----------------------------------------------------------------- models
    private File modelsDir() {
        File dir = new File(getFilesDir(), "python/data/models");
        dir.mkdirs();
        return dir;
    }

    private void showModels() {
        JSONObject data = modelsJson();
        final List<String> labels = new ArrayList<>();
        final List<Runnable> actions = new ArrayList<>();

        if (data != null) {
            org.json.JSONArray installed = data.optJSONArray("installed");
            if (installed != null) {
                for (int i = 0; i < installed.length(); i++) {
                    JSONObject item = installed.optJSONObject(i);
                    if (item == null) {
                        continue;
                    }
                    String file = item.optString("file");
                    long bytes = item.optLong("bytes", 0);
                    boolean active = item.optBoolean("active", false);
                    labels.add((active ? "✓ " : "• ") + file + "  —  " + (bytes / (1024 * 1024)) + " ميجا");
                    final File target = new File(modelsDir(), file);
                    actions.add(() -> activate(target));
                }
            }
            org.json.JSONArray models = data.optJSONArray("models");
            if (models != null) {
                for (int i = 0; i < models.length(); i++) {
                    JSONObject model = models.optJSONObject(i);
                    if (model == null) {
                        continue;
                    }
                    String file = model.optString("file");
                    boolean already = false;
                    if (installed != null) {
                        for (int k = 0; k < installed.length(); k++) {
                            JSONObject item = installed.optJSONObject(k);
                            if (item != null && file.equals(item.optString("file"))) {
                                already = true;
                            }
                        }
                    }
                    if (already) {
                        continue;
                    }
                    long bytes = model.optLong("bytes", 0);
                    String name = model.optString("name", file);
                    boolean recommended = model.optBoolean("recommended", false);
                    labels.add((recommended ? "★ تحميل: " : "تحميل: ") + name
                            + "  —  " + (bytes / (1024 * 1024)) + " ميجا");
                    final String url = model.optString("url", "");
                    final String note = model.optString("note", "");
                    actions.add(() -> downloadInfo(name, url, note));
                }
            }
        }

        labels.add("➕ استيراد ملف .gguf من الفون");
        actions.add(this::pickFile);

        new AlertDialog.Builder(this)
                .setTitle("الموديلات")
                .setItems(labels.toArray(new String[0]), (dialog, which) -> actions.get(which).run())
                .setNegativeButton("إلغاء", null)
                .show();
    }

    /**
     * The app does not download weights itself in this version: a resumable
     * downloader that survives the app being killed is its own piece of work, and
     * a half-downloaded model that pretends to be installed is worse than none.
     * So it opens the model's page, and the file comes back through the importer,
     * which checks it before it is accepted.
     */
    private void downloadInfo(String name, String url, String note) {
        new AlertDialog.Builder(this)
                .setTitle(name)
                .setMessage(note + "\n\nالتطبيق مابينزّلش الموديل بنفسه في النسخة دي. "
                        + "هيفتح صفحة التحميل في المتصفح، تنزّله، وبعدها ترجع تستورده من "
                        + "«➕ استيراد ملف .gguf». الاستيراد بيتأكد إن الملف GGUF قبل ما يقبله.")
                .setPositiveButton("افتح صفحة التحميل", (dialog, which) -> {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                    } catch (Exception problem) {
                        say("مش قادر أفتح المتصفح: " + problem);
                    }
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    private JSONObject modelsJson() {
        try {
            java.net.HttpURLConnection connection = (java.net.HttpURLConnection) new java.net.URL(
                    "http://127.0.0.1:" + PORT + "/phone/models").openConnection();
            connection.setConnectTimeout(3000);
            connection.setReadTimeout(3000);
            if (connection.getResponseCode() != 200) {
                return null;
            }
            InputStream body = connection.getInputStream();
            java.util.Scanner scanner = new java.util.Scanner(body, "UTF-8").useDelimiter("\\A");
            String text = scanner.hasNext() ? scanner.next() : "{}";
            connection.disconnect();
            return new JSONObject(text);
        } catch (Exception problem) {
            return null;
        }
    }

    /** Make an installed model the active one, without restarting anything. */
    private void activate(File file) {
        File active = new File(modelsDir(), "model.gguf");
        try {
            if (!file.getAbsoluteFile().equals(active.getAbsoluteFile())) {
                File temporary = new File(modelsDir(), "model.gguf.swap");
                copy(file, temporary);
                if (!temporary.renameTo(active)) {
                    throw new IOException("could not switch the active model");
                }
                file.delete();
            }
            say("الموديل النشط: " + file.getName());
        } catch (IOException problem) {
            say("مش قادر أبدّل الموديل: " + problem);
        }
    }

    private void pickFile() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        startActivityForResult(intent, PICK_MODEL);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != PICK_MODEL) {
            return;
        }
        if (resultCode != RESULT_OK || data == null || data.getData() == null) {
            say("مفيش ملف مختار.");
            return;
        }
        Uri source = data.getData();
        new Thread(() -> importModel(source), "phone-model-import").start();
    }

    private void importModel(Uri source) {
        copying = true;
        File partial = new File(modelsDir(), "model.gguf.part");
        try {
            String name = displayName(source);
            if (!name.toLowerCase().endsWith(".gguf")) {
                say("الملف ده مش .gguf: " + name);
                return;
            }
            long size = sizeOf(source);
            long free = modelsDir().getUsableSpace();
            if (size <= 0) {
                say("مش قادر أقرأ حجم الملف. جرّب ملف تاني.");
                return;
            }
            if (size + GGUF_MIN_BYTES > free) {
                say("المساحة مش كفاية: الملف " + (size / (1024 * 1024)) + " ميجا والمتاح "
                        + (free / (1024 * 1024)) + " ميجا.");
                return;
            }
            say("بنقل الموديل… 0 / " + (size / (1024 * 1024)) + " ميجا");
            copyWithProgress(source, partial, size);
            if (!looksLikeGguf(partial)) {
                partial.delete();
                say("الملف مش GGUF صالح (البصمة غلط). اتحذف، جرّب ملف تاني.");
                return;
            }
            File active = new File(modelsDir(), "model.gguf");
            if (!partial.renameTo(active)) {
                throw new IOException("could not move the finished file into place");
            }
            say("تم. الموديل النشط: " + (active.length() / (1024 * 1024)) + " ميجا");
        } catch (Throwable problem) {
            partial.delete();
            say("نقل الموديل فشل: " + problem);
        } finally {
            copying = false;
        }
    }

    private void copyWithProgress(Uri source, File target, long size) throws IOException {
        try (InputStream in = getContentResolver().openInputStream(source);
             OutputStream out = new FileOutputStream(target)) {
            if (in == null) {
                throw new IOException("could not open the chosen file");
            }
            byte[] buffer = new byte[1024 * 1024];
            long total = 0;
            int lastShown = -1;
            int read;
            while ((read = in.read(buffer)) > 0) {
                out.write(buffer, 0, read);
                total += read;
                int percent = (int) (total * 100 / size);
                if (percent >= lastShown + 5) {
                    lastShown = percent;
                    int done = (int) (total / (1024 * 1024));
                    say("بنقل الموديل… " + percent + "% (" + done + " / " + (size / (1024 * 1024)) + " ميجا)");
                }
            }
            out.flush();
            if (total < GGUF_MIN_BYTES) {
                throw new IOException("the file is too small to be a model");
            }
        }
    }

    /** The first four bytes of a GGUF are the magic, then a little-endian version. */
    private boolean looksLikeGguf(File file) {
        try (FileInputStream in = new FileInputStream(file)) {
            byte[] magic = new byte[4];
            if (in.read(magic) != 4) {
                return false;
            }
            return magic[0] == 'G' && magic[1] == 'G' && magic[2] == 'U' && magic[3] == 'F';
        } catch (IOException problem) {
            return false;
        }
    }

    private String displayName(Uri uri) {
        try (android.database.Cursor cursor = getContentResolver().query(uri, null, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (index >= 0) {
                    String value = cursor.getString(index);
                    if (value != null) {
                        return value;
                    }
                }
            }
        } catch (Exception ignored) {
            // fall through to the path
        }
        String path = uri.getLastPathSegment();
        return path == null ? "model.gguf" : path;
    }

    private long sizeOf(Uri uri) {
        try (android.database.Cursor cursor = getContentResolver().query(uri, null, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int index = cursor.getColumnIndex(OpenableColumns.SIZE);
                if (index >= 0 && !cursor.isNull(index)) {
                    return cursor.getLong(index);
                }
            }
        } catch (Exception ignored) {
            // unknown size
        }
        return -1;
    }

    /** A copy that was killed last time must not be mistaken for a model. */
    private void clearPartialCopies(File home) {
        File[] stale = new File(home, "data/models").listFiles(
                (d, name) -> name.endsWith(".part") || name.endsWith(".swap"));
        if (stale != null) {
            for (File file : stale) {
                file.delete();
            }
        }
    }

    private void copy(File from, File to) throws IOException {
        try (InputStream in = new FileInputStream(from); OutputStream out = new FileOutputStream(to)) {
            byte[] buffer = new byte[1024 * 1024];
            int read;
            while ((read = in.read(buffer)) > 0) {
                out.write(buffer, 0, read);
            }
        }
    }

    // --------------------------------------------------------------- unpack
    private void unpack(String asset, File target) throws IOException {
        try (ZipInputStream zip = new ZipInputStream(getAssets().open(asset))) {
            ZipEntry entry;
            byte[] buffer = new byte[64 * 1024];
            while ((entry = zip.getNextEntry()) != null) {
                File out = new File(target, entry.getName());
                if (entry.isDirectory()) {
                    out.mkdirs();
                    continue;
                }
                File parent = out.getParentFile();
                if (parent != null) {
                    parent.mkdirs();
                }
                try (OutputStream stream = new FileOutputStream(out)) {
                    int read;
                    while ((read = zip.read(buffer)) > 0) {
                        stream.write(buffer, 0, read);
                    }
                }
            }
        }
    }

    /** Extension modules cannot be imported from a zip, so they land on disk. */
    private void unpackLibs(File home) throws IOException {
        File dynload = new File(home, "lib/python3.13/lib-dynload");
        dynload.mkdirs();
        for (String name : getAssets().list("libs")) {
            try (InputStream in = getAssets().open("libs/" + name);
                 OutputStream out = new FileOutputStream(new File(dynload, name))) {
                byte[] buffer = new byte[64 * 1024];
                int read;
                while ((read = in.read(buffer)) > 0) {
                    out.write(buffer, 0, read);
                }
            }
        }
    }

    // --------------------------------------------------------------- failure
    /**
     * A failure the owner can read and act on: what broke, the last lines of
     * Python's own log, and a tap to try again. Never a blank screen.
     */
    private void fail(String headline, String detail) {
        String tail = detail == null ? "" : detail.trim();
        if (tail.length() > 900) {
            tail = tail.substring(tail.length() - 900);
        }
        String text = headline + "\n\n" + tail + "\n\n(اضغط هنا لإعادة المحاولة)";
        runOnUiThread(() -> {
            banner.setText(text);
            banner.setTextIsSelectable(true);
            banner.setOnClickListener(v -> recreate());
        });
    }

    private String tailOfLog() {
        try {
            File log = new File(getFilesDir(), "python.log");
            if (!log.exists()) {
                return "";
            }
            byte[] all = new byte[(int) Math.min(log.length(), 4096)];
            try (FileInputStream in = new FileInputStream(log)) {
                long skip = log.length() - all.length;
                long skipped = 0;
                while (skipped < skip) {
                    long step = in.skip(skip - skipped);
                    if (step <= 0) {
                        break;
                    }
                    skipped += step;
                }
                int read = in.read(all);
                return read > 0 ? new String(all, 0, read, "UTF-8") : "";
            }
        } catch (Exception problem) {
            return "";
        }
    }

    // ---------------------------------------------------------------- helpers
    private void say(String text) {
        runOnUiThread(() -> banner.setText(text));
    }

    private static void sleep(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }

    @Override
    public void onBackPressed() {
        if (loaded && web.canGoBack()) {
            web.goBack();
            return;
        }
        super.onBackPressed();
    }
}
