package com.youssefai.phone;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * The phone's window onto the real agent.
 *
 * Nothing here is the agent: the agent is app/ running on the embedded CPython in
 * this process. This activity unpacks the interpreter and the app into the app's
 * private storage the first time, starts it, waits for it to answer on loopback,
 * and shows its own UI in a WebView. The banner above the WebView carries the
 * facts the phone must not hide: which model is loaded, and how fast it is.
 */
public class MainActivity extends Activity {
    private static final int PORT = 8731;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private WebView web;
    private TextView banner;
    private boolean loaded = false;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);

        banner = new TextView(this);
        banner.setText("بحمّل المحرك…");
        banner.setGravity(Gravity.CENTER);
        banner.setPadding(24, 24, 24, 24);
        banner.setTextSize(14f);
        banner.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        banner.setTextDirection(View.TEXT_DIRECTION_RTL);
        root.addView(banner, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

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
            say("بشغّل الوكيل…");
            int code = PyBridge.start(home.getAbsolutePath(), script.getAbsolutePath(),
                    new File(getFilesDir(), "python.log").getAbsolutePath());
            if (code != 0) {
                say("التشغيل فشل:\n" + PyBridge.lastError());
                return;
            }
        } catch (Throwable problem) {
            say("فشل التحضير:\n" + problem);
            return;
        }

        for (int attempt = 0; attempt < 240; attempt++) {
            if (healthy()) {
                openApp();
                return;
            }
            sleep(500);
        }
        say("الوكيل ماردّش على 127.0.0.1:" + PORT + ". شوف python.log");
    }

    private boolean healthy() {
        try {
            HttpURLConnection connection = (HttpURLConnection) new URL(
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
            String status = status();
            if (status != null) {
                say(status);
            }
            sleep(4000);
        }
    }

    /** The model and the speed, straight from the backend, on one line. */
    private String status() {
        try {
            HttpURLConnection connection = (HttpURLConnection) new URL(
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
            JSONObject json = new JSONObject(text);
            String model = json.optString("model_name", json.optString("model", ""));
            double speed = json.optDouble("tokens_per_second", 0.0);
            boolean ready = json.optBoolean("loaded", false);
            String error = json.optString("error", "");
            if (!error.isEmpty()) {
                return "الموديل: " + model + " · " + error;
            }
            String line = "الموديل: " + model + " · " + (ready ? "جاهز" : "بيتحمّل");
            if (speed > 0) {
                line += " · السرعة: " + speed + " توكن/ثانية";
            }
            return line;
        } catch (Exception problem) {
            return null;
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
