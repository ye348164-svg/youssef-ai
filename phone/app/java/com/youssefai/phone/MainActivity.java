package com.youssefai.phone;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FileWriter;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.Date;
import java.util.List;
import java.util.Locale;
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
 * When something breaks, the screen has to say what broke: the last lines of the
 * log, the exit status, the paths that were used, and one button that sends the
 * whole log somewhere. A failure nobody can read is a failure nobody can fix.
 */
public class MainActivity extends Activity {

    /**
     * The page's only access to the key store.
     *
     * Every method returns a string: a JSON object for the list, "true"/"false"
     * for a write. Nothing here throws across the bridge, because a Java
     * exception in a JavaScript call is a blank screen with no explanation.
     */
    static final class KeyBridge {
        private final SecureKeys keys;

        KeyBridge(Activity activity) {
            this.keys = new SecureKeys(activity);
        }

        @android.webkit.JavascriptInterface
        public String all() {
            return keys.all();
        }

        @android.webkit.JavascriptInterface
        public boolean set(String provider, String value) {
            try {
                keys.put(provider, value);
                return true;
            } catch (Exception exc) {
                return false;
            }
        }

        @android.webkit.JavascriptInterface
        public boolean remove(String provider) {
            keys.remove(provider);
            return true;
        }
    }

    /**
     * Voice, from Android's own engines: SpeechRecognizer for hearing and
     * TextToSpeech for speaking. No key, no account, no network. Every failure
     * comes back to the page as a sentence the user can read, because a button
     * that does nothing is the worst outcome.
     */
    static final class VoiceBridge implements android.speech.RecognitionListener {
        static final int ASK_MIC = 7;

        private final Activity activity;
        private final Handler ui = new Handler(Looper.getMainLooper());
        private android.webkit.WebView web;
        private android.speech.SpeechRecognizer recognizer;
        private android.speech.tts.TextToSpeech tts;
        private volatile boolean ttsReady = false;
        private volatile String ttsProblem = "";
        private volatile String lastHeard = "";

        VoiceBridge(Activity activity) {
            this.activity = activity;
            this.tts = new android.speech.tts.TextToSpeech(activity, status -> {
                if (status != android.speech.tts.TextToSpeech.SUCCESS) {
                    ttsProblem = "محرك الكلام على الجهاز مش جاهز";
                    return;
                }
                int result = tts.setLanguage(new java.util.Locale("ar"));
                if (result == android.speech.tts.TextToSpeech.LANG_MISSING_DATA
                        || result == android.speech.tts.TextToSpeech.LANG_NOT_SUPPORTED) {
                    ttsProblem = "الصوت العربي مش متسطّب على الجهاز. نزّله من إعدادات أندرويد ← "
                            + "اللغة والإدخال ← إخراج النص إلى كلام.";
                    return;
                }
                tts.setSpeechRate(0.95f);
                ttsReady = true;
                ttsProblem = "";
            });
        }

        void attach(android.webkit.WebView view) {
            this.web = view;
        }

        private void emit(String json) {
            if (web == null) {
                return;
            }
            ui.post(() -> web.evaluateJavascript("window.voiceEvent(" + json + ");", null));
        }

        private static String quote(String text) {
            if (text == null) {
                return "\"\"";
            }
            return org.json.JSONObject.quote(text);
        }

        @android.webkit.JavascriptInterface
        public String available() {
            boolean recognizer = false;
            String reason = "";
            try {
                recognizer = android.speech.SpeechRecognizer.isRecognitionAvailable(activity);
            } catch (Throwable problem) {
                reason = String.valueOf(problem);
            }
            if (!recognizer && reason.isEmpty()) {
                reason = "محرك التعرف على الكلام مش موجود على الجهاز. محتاج تطبيق جوجل "
                        + "(Google) أو أي محرك تعرّف مثبّت.";
            }
            return "{\"recognizer\":" + recognizer
                    + ",\"recognizerProblem\":" + quote(reason)
                    + ",\"tts\":" + ttsReady
                    + ",\"ttsProblem\":" + quote(ttsProblem) + "}";
        }

        @android.webkit.JavascriptInterface
        public String start() {
            if (!android.speech.SpeechRecognizer.isRecognitionAvailable(activity)) {
                emit("{\"type\":\"error\",\"message\":" + quote(
                        "محرك التعرف على الكلام مش موجود على الجهاز.") + "}");
                return "unavailable";
            }
            if (activity.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                    != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                ui.post(() -> activity.requestPermissions(
                        new String[]{android.Manifest.permission.RECORD_AUDIO}, ASK_MIC));
                return "asking";
            }
            ui.post(this::listen);
            return "listening";
        }

        void onPermission(boolean granted) {
            if (granted) {
                ui.post(this::listen);
            } else {
                emit("{\"type\":\"error\",\"message\":" + quote(
                        "من غير إذن المايك مفيش صوت. تقدر تكمّل بالكتابة عادي.") + "}");
            }
        }

        private void listen() {
            try {
                if (recognizer == null) {
                    recognizer = android.speech.SpeechRecognizer.createSpeechRecognizer(activity);
                    recognizer.setRecognitionListener(this);
                }
                android.content.Intent intent = new android.content.Intent(
                        android.speech.RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
                intent.putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                        android.speech.RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
                intent.putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE,
                        new java.util.Locale("ar", "EG").toLanguageTag());
                intent.putExtra(android.speech.RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "ar-EG");
                intent.putExtra(android.speech.RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
                intent.putExtra(android.speech.RecognizerIntent.EXTRA_MAX_RESULTS, 3);
                recognizer.startListening(intent);
                emit("{\"type\":\"state\",\"state\":\"listening\"}");
            } catch (Throwable problem) {
                emit("{\"type\":\"error\",\"message\":" + quote(String.valueOf(problem)) + "}");
            }
        }

        @android.webkit.JavascriptInterface
        public void stop() {
            ui.post(() -> {
                if (recognizer != null) {
                    recognizer.stopListening();
                }
            });
        }

        @android.webkit.JavascriptInterface
        public boolean speak(String text) {
            if (!ttsReady || text == null || text.trim().isEmpty()) {
                return false;
            }
            tts.speak(text, android.speech.tts.TextToSpeech.QUEUE_FLUSH, null, "reply");
            return true;
        }

        @android.webkit.JavascriptInterface
        public void shut() {
            if (tts != null) {
                tts.stop();
            }
        }

        @android.webkit.JavascriptInterface
        public String problem() {
            return ttsProblem;
        }

        // ---------------------------------------------------- RecognitionListener
        @Override
        public void onReadyForSpeech(android.os.Bundle params) {
        }

        @Override
        public void onBeginningOfSpeech() {
        }

        @Override
        public void onRmsChanged(float rms) {
        }

        @Override
        public void onBufferReceived(byte[] buffer) {
        }

        @Override
        public void onEndOfSpeech() {
            emit("{\"type\":\"state\",\"state\":\"thinking\"}");
        }

        @Override
        public void onError(int error) {
            String message;
            switch (error) {
                case android.speech.SpeechRecognizer.ERROR_NO_MATCH:
                    message = "مسعتش كلام واضح. جرّب تاني.";
                    break;
                case android.speech.SpeechRecognizer.ERROR_SPEECH_TIMEOUT:
                    message = "مفيش كلام وصل. دوس المايك واتكلم.";
                    break;
                case android.speech.SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS:
                    message = "إذن المايك مش متفعّل.";
                    break;
                case android.speech.SpeechRecognizer.ERROR_NETWORK:
                case android.speech.SpeechRecognizer.ERROR_NETWORK_TIMEOUT:
                    message = "محرك التعرّف محتاج نت في الجهاز ده. جرّب تكتب.";
                    break;
                default:
                    message = "التعرّف على الكلام وقف (كود " + error + ").";
            }
            emit("{\"type\":\"error\",\"message\":" + quote(message) + "}");
        }

        @Override
        public void onResults(android.os.Bundle results) {
            String text = firstResult(results);
            if (text.isEmpty()) {
                emit("{\"type\":\"error\",\"message\":" + quote("مسعتش كلام واضح.") + "}");
                return;
            }
            lastHeard = text;
            emit("{\"type\":\"final\",\"text\":" + quote(text) + "}");
        }

        @Override
        public void onPartialResults(android.os.Bundle partial) {
            String text = firstResult(partial);
            if (!text.isEmpty()) {
                emit("{\"type\":\"partial\",\"text\":" + quote(text) + "}");
            }
        }

        @Override
        public void onEvent(int type, android.os.Bundle params) {
        }

        private static String firstResult(android.os.Bundle bundle) {
            if (bundle == null) {
                return "";
            }
            java.util.ArrayList<String> list = bundle.getStringArrayList(
                    android.speech.SpeechRecognizer.RESULTS_RECOGNITION);
            return list == null || list.isEmpty() || list.get(0) == null ? "" : list.get(0).trim();
        }
    }

    private static final int PORT = 8731;
    private static final int PICK_MODEL = 42;
    private static final long GGUF_MIN_BYTES = 1L * 1024 * 1024;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private WebView web;
    private TextView banner;
    private TextView logView;
    private TextView stageView;
    private TextView versionView;
    private ScrollView logScroll;
    private volatile boolean aborted = false;
    private Button choose;
    private Button share;
    private VoiceBridge voice;
    private boolean loaded = false;
    private volatile boolean copying = false;
    private int lastHealthCode = -1;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);

        // The version on the screen, not only in the APK: a phone that installed an
        // older download looks exactly like a phone with a broken build.
        versionView = new TextView(this);
        versionView.setText("YOUSSEF AI · " + versionName());
        versionView.setTextSize(11f);
        versionView.setGravity(Gravity.CENTER);
        versionView.setPadding(20, 8, 20, 0);
        versionView.setTextDirection(View.TEXT_DIRECTION_RTL);
        root.addView(versionView, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        stageView = new TextView(this);
        stageView.setText("ببدأ…");
        stageView.setTextSize(13f);
        stageView.setGravity(Gravity.CENTER);
        stageView.setPadding(24, 10, 24, 4);
        stageView.setTextDirection(View.TEXT_DIRECTION_RTL);
        root.addView(stageView, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        banner = new TextView(this);
        banner.setText("بحمّل المحرك…");
        banner.setGravity(Gravity.CENTER);
        banner.setPadding(24, 18, 24, 10);
        banner.setTextSize(14f);
        banner.setTextDirection(View.TEXT_DIRECTION_RTL);
        root.addView(banner, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        LinearLayout buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.HORIZONTAL);
        buttons.setGravity(Gravity.CENTER);
        choose = new Button(this);
        choose.setText("اختار موديل");
        choose.setVisibility(View.GONE);
        choose.setOnClickListener(v -> showModels());
        share = new Button(this);
        share.setText("شارك اللوج");
        share.setVisibility(View.GONE);
        share.setOnClickListener(v -> shareLog());
        buttons.addView(choose);
        buttons.addView(share);
        root.addView(buttons, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        // The log, on screen, monospace, scrollable and selectable: the thing the
        // first failure on his phone did not have.
        logView = new TextView(this);
        logView.setTypeface(Typeface.MONOSPACE);
        logView.setTextSize(11f);
        logView.setTextIsSelectable(true);
        logView.setPadding(20, 12, 20, 12);
        logScroll = new ScrollView(this);
        logScroll.addView(logView);
        LinearLayout.LayoutParams logParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        root.addView(logScroll, logParams);

        web = new WebView(this);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        // The keys screen reads and writes through this bridge: the values live
        // in the Android keystore, and the page only ever sees them to hand them
        // to the backend that is running in this same app.
        web.addJavascriptInterface(new KeyBridge(this), "YoussefKeys");
        voice = new VoiceBridge(this);
        voice.attach(web);
        web.addJavascriptInterface(voice, "YoussefVoice");
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        String lang = java.util.Locale.getDefault().getLanguage();
        web.setLayoutDirection("ar".equals(lang)
                ? View.LAYOUT_DIRECTION_RTL : View.LAYOUT_DIRECTION_LTR);
        web.setWebViewClient(new WebViewClient() {
            // The page holds JavaScript bridges (keys, voice). It must never
            // navigate away from the loopback backend: an external link opens
            // in the browser, where no bridge exists.
            @Override
            public boolean shouldOverrideUrlLoading(WebView view,
                                                    android.webkit.WebResourceRequest request) {
                android.net.Uri url = request.getUrl();
                String host = url == null ? null : url.getHost();
                if ("127.0.0.1".equals(host) || "localhost".equals(host)) return false;
                try {
                    startActivity(new android.content.Intent(
                            android.content.Intent.ACTION_VIEW, url));
                } catch (Exception ignored) {
                    // No browser to hand it to: staying put is the safe outcome.
                }
                return true;
            }
        });
        root.addView(web, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        setContentView(root);
        new Thread(this::boot, "phone-boot").start();
    }

    // ------------------------------------------------------------------ boot
    private void boot() {
        File home = new File(getFilesDir(), "python");
        File script = new File(home, "profile/bootstrap.py");
        File log = new File(getFilesDir(), "python.log");
        // First line in the file, before anything is unpacked or started: an empty
        // log then means the problem is before the app's own code.
        diag("boot: YOUSSEF AI " + versionName() + " starting");
        startLogTicker();
        diag("boot: filesDir=" + getFilesDir().getAbsolutePath());
        diag("boot: python home=" + home.getAbsolutePath() + " exists=" + home.exists());
        diag("boot: bootstrap=" + script.getAbsolutePath() + " exists=" + script.exists());
        // The log can be shared from the first second: a screen that just sits
        // there with no way to send the reason is worse than a failure message.
        runOnUiThread(() -> share.setVisibility(View.VISIBLE));
        // Everything the user owns (model, database, workspace) lives here, outside
        // the code tree, so replacing the tree on an app update never touches it.
        File data = new File(getFilesDir(), "data");
        // MIN_VALUE means "the interpreter has not returned yet".
        final int[] bridgeResult = {Integer.MIN_VALUE};
        try {
            data.mkdirs();
            stage("بنقل البيانات…");
            migrateLegacyData(home, data);
            stage("نقلت البيانات");
            File stamp = new File(getFilesDir(), "pyroot.version");
            String version = installedVersion();
            String stamped = readText(stamp);
            // An app update must replace the unpacked tree. Leaving the old one in
            // place is what made a phone run import an extension module from a tree
            // that no longer matches the APK.
            if (!script.exists() || !version.equals(stamped)) {
                stage("بفكّ الشجرة…");
                deleteTree(home);
                int entries = unpack("pyroot.zip", home);
                writeText(stamp, version);
                // Only data goes here: pure-Python stdlib, the app, the profile.
                // Native modules never do, because Android 10+ will not dlopen a
                // library from this directory.
                diag("boot: pyroot.zip extracted " + entries + " entries for version " + version);
                stage("فكيت الشجرة (" + entries + " ملف)");
            }
            clearPartialCopies(home);
            diag("boot: profile/bootstrap.py exists=" + script.exists()
                    + " app/main.py exists=" + new File(home, "app/main.py").exists()
                    + " stdlib exists=" + new File(home, "lib/python3.13/os.py").exists());
            stage("بشغّل بايثون…");
            diag("boot: starting the interpreter");
            String nativeLibs = getApplicationInfo().nativeLibraryDir;
            diag("boot: nativeLibraryDir=" + nativeLibs);
            final String homePath = home.getAbsolutePath();
            final String scriptPath = script.getAbsolutePath();
            final String logPath = log.getAbsolutePath();
            final String dataPath = data.getAbsolutePath();
            // On its own thread, and the boot thread never waits for it. A call
            // into the interpreter can block for as long as Python keeps running -
            // that is what left the screen on "بشغّل الوكيل…" forever while the
            // server was in fact answering on loopback. Whether the app is ready is
            // decided by the health check below, not by this call returning.
            Thread python = new Thread(() -> {
                try {
                    bridgeResult[0] = PyBridge.start(homePath, scriptPath, logPath,
                            nativeLibs, dataPath);
                    diag("boot: PyBridge.start returned " + bridgeResult[0]);
                    stage("بايثون رجع بكود " + bridgeResult[0]);
                    if (bridgeResult[0] != 0) {
                        diag("boot: PyBridge.lastError = " + PyBridge.lastError());
                    }
                } catch (Throwable problem) {
                    bridgeResult[0] = -1;
                    diag("boot: PyBridge.start threw " + problem);
                }
            }, "python-bridge");
            python.start();
            stage("بشغّل بايثون…");
            // 45 seconds is far longer than this interpreter needs; past that it is
            // stuck, and waiting another 45 tells nobody anything.
            ui.postDelayed(() -> {
                if (bridgeResult[0] == Integer.MIN_VALUE && !loaded && !aborted) {
                    aborted = true;
                    diag("boot: the interpreter has not returned after 45s");
                    fail("بايثون واقف من غير ما يرد (٤٥ ثانية)", PyBridge.lastError());
                }
            }, 45_000);
        } catch (Throwable problem) {
            diag("boot: threw " + problem);
            fail("فشل التحضير", String.valueOf(problem));
            return;
        }

        long waitStarted = System.currentTimeMillis();
        for (int attempt = 0; attempt < 180; attempt++) {
            if (aborted) {
                return;
            }
            if (healthy()) {
                openApp();
                return;
            }
            // A number that moves says "still working"; a still screen says
            // "broken" even when it is not.
            if (attempt % 6 == 0) {
                long seconds = (System.currentTimeMillis() - waitStarted) / 1000;
                stage("بستنى السيرفر… " + seconds + " ثانية");
            }
            sleep(500);
        }
        diag("boot: the server never answered on 127.0.0.1:" + PORT);
        String detail = "";
        if (bridgeResult[0] != Integer.MIN_VALUE && bridgeResult[0] != 0) {
            detail = PyBridge.lastError();
        }
        fail("الوكيل ماردّش على 127.0.0.1:" + PORT + " بعد ٩٠ ثانية", detail);
    }

    private boolean healthy() {
        try {
            java.net.HttpURLConnection connection = (java.net.HttpURLConnection) new java.net.URL(
                    "http://127.0.0.1:" + PORT + "/api/health").openConnection();
            connection.setConnectTimeout(1500);
            connection.setReadTimeout(1500);
            int code = connection.getResponseCode();
            connection.disconnect();
            // Any HTTP status means the server is up and answering. A refusal
            // (403/401) is a different problem with a visible page, not a reason
            // to sit on "waiting for the server" for 90 seconds.
            if (code != lastHealthCode) {
                lastHealthCode = code;
                diag("boot: /api/health answered " + code);
            }
            return code > 0;
        } catch (IOException notYet) {
            return false;
        }
    }

    private void openApp() {
        diag("boot: the server answered, opening the app");
        runOnUiThread(() -> {
            logScroll.setVisibility(View.GONE);
            share.setVisibility(View.GONE);
            if (stageView != null) {
                stageView.setVisibility(View.GONE);
            }
            banner.setVisibility(View.VISIBLE);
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

    // --------------------------------------------------------------- failure
    /**
     * A failure the owner can read and act on: what broke, the last lines of the
     * log on screen, and one button that sends the whole log somewhere.
     */
    private void fail(String headline, String detail) {
        aborted = true;
        String log = readLog(200_000);
        String tail = lastLines(log, 20);
        StringBuilder text = new StringBuilder();
        text.append(headline).append("\n\n");
        if (detail != null && !detail.trim().isEmpty()) {
            text.append(detail.trim()).append("\n\n");
        }
        if (tail.trim().isEmpty()) {
            text.append("اللوج فاضي. المسارات اللي اتفحصت:\n");
            text.append("  ").append(new File(getFilesDir(), "python").getAbsolutePath()).append("\n");
            text.append("  ").append(new File(getFilesDir(), "python/profile/bootstrap.py").getAbsolutePath()).append("\n");
            text.append("  ").append(new File(getFilesDir(), "python.log").getAbsolutePath()).append("\n");
        } else {
            text.append("آخر سطور اللوج:\n").append(tail);
        }
        runOnUiThread(() -> {
            banner.setText(headline);
            banner.setTextIsSelectable(true);
            banner.setOnClickListener(v -> recreate());
            logView.setText(text.toString());
            logScroll.setVisibility(View.VISIBLE);
            share.setVisibility(View.VISIBLE);
        });
    }

    private void shareLog() {
        String log = readLog(400_000);
        if (log.isEmpty()) {
            log = "(python.log is empty)";
        }
        Intent send = new Intent(Intent.ACTION_SEND);
        send.setType("text/plain");
        send.putExtra(Intent.EXTRA_SUBJECT, "YOUSSEF AI phone log");
        send.putExtra(Intent.EXTRA_TEXT, log);
        startActivity(Intent.createChooser(send, "شارك اللوج"));
    }

    /** Two copies: the app's own folder, and one a file manager can open. */
    private File[] logFiles() {
        File external = null;
        try {
            external = getExternalFilesDir(null);
        } catch (Exception ignored) {
            external = null;
        }
        if (external == null) {
            return new File[]{new File(getFilesDir(), "python.log")};
        }
        return new File[]{new File(getFilesDir(), "python.log"), new File(external, "python.log")};
    }

    private String readLog(int limit) {
        File log = logFiles()[0];
        if (!log.exists()) {
            return "";
        }
        try (FileInputStream in = new FileInputStream(log)) {
            long length = log.length();
            long skip = Math.max(0, length - limit);
            long skipped = 0;
            while (skipped < skip) {
                long step = in.skip(skip - skipped);
                if (step <= 0) {
                    break;
                }
                skipped += step;
            }
            byte[] buffer = new byte[(int) Math.min(limit, length)];
            int read = in.read(buffer);
            return read > 0 ? new String(buffer, 0, read, "UTF-8") : "";
        } catch (Exception problem) {
            return "";
        }
    }

    private static String lastLines(String text, int count) {
        if (text == null || text.isEmpty()) {
            return "";
        }
        String[] lines = text.split("\n", -1);
        int start = Math.max(0, lines.length - count);
        StringBuilder out = new StringBuilder();
        for (int i = start; i < lines.length; i++) {
            out.append(lines[i]).append("\n");
        }
        return out.toString();
    }

    // ------------------------------------------------------------------ diag
    /** Every step the startup takes, in the same file Python writes to. */
    private void diag(String line) {
        String stamp = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date());
        for (File target : logFiles()) {
            try (FileWriter writer = new FileWriter(target, true)) {
                writer.write("[" + stamp + "] java: " + line + "\n");
            } catch (Exception ignored) {
                // diagnostics must never be the reason something fails
            }
        }
    }

    // --------------------------------------------------------------- unpack
    /** The installed version, so the unpacked tree can be replaced when it changes. */
    private String installedVersion() {
        try {
            PackageInfo info = getPackageManager().getPackageInfo(getPackageName(), 0);
            return info.versionCode + "/" + info.versionName;
        } catch (Throwable problem) {
            return "unknown";
        }
    }

    private static String readText(File file) {
        if (!file.exists()) {
            return "";
        }
        try (FileInputStream in = new FileInputStream(file)) {
            byte[] buffer = new byte[(int) file.length()];
            int read = in.read(buffer);
            return read <= 0 ? "" : new String(buffer, 0, read, "UTF-8").trim();
        } catch (IOException problem) {
            return "";
        }
    }

    private static void writeText(File file, String text) {
        try (FileOutputStream out = new FileOutputStream(file)) {
            out.write(text.getBytes("UTF-8"));
        } catch (IOException problem) {
            // The stamp is an optimisation; the next launch simply unpacks again.
        }
    }

    private static void deleteTree(File file) {
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) {
                deleteTree(child);
            }
        }
        file.delete();
    }

    /** Older builds kept the model and the database inside the code tree. */
    private void migrateLegacyData(File home, File data) {
        File legacy = new File(home, "data");
        String[] names = legacy.list();
        if (names == null || names.length == 0) {
            return;
        }
        boolean moved = false;
        for (String name : names) {
            File from = new File(legacy, name);
            File to = new File(data, name);
            if (to.exists()) {
                continue;
            }
            if (from.renameTo(to)) {
                moved = true;
                continue;
            }
            try {
                copyTree(from, to);
                deleteTree(from);
                moved = true;
            } catch (IOException problem) {
                diag("boot: could not move " + from + ": " + problem);
            }
        }
        if (moved) {
            diag("boot: moved the model and data out of the code tree into " + data);
        }
    }

    private static void copyTree(File from, File to) throws IOException {
        if (from.isDirectory()) {
            to.mkdirs();
            File[] children = from.listFiles();
            if (children != null) {
                for (File child : children) {
                    copyTree(child, new File(to, child.getName()));
                }
            }
            return;
        }
        File parent = to.getParentFile();
        if (parent != null) {
            parent.mkdirs();
        }
        try (FileInputStream in = new FileInputStream(from);
             FileOutputStream out = new FileOutputStream(to)) {
            byte[] buffer = new byte[64 * 1024];
            int read;
            while ((read = in.read(buffer)) > 0) {
                out.write(buffer, 0, read);
            }
        }
    }

    private int unpack(String asset, File target) throws IOException {
        int entries = 0;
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
                entries++;
            }
        }
        return entries;
    }

    // ---------------------------------------------------------------- helpers
    @Override
    public void onRequestPermissionsResult(int request, String[] permissions, int[] granted) {
        super.onRequestPermissionsResult(request, permissions, granted);
        if (request == VoiceBridge.ASK_MIC && voice != null) {
            voice.onPermission(granted.length > 0
                    && granted[0] == android.content.pm.PackageManager.PERMISSION_GRANTED);
        }
    }

    /** One line per stage, on the screen and in the file, so a still screen still says where. */
    private void stage(String text) {
        diag("stage: " + text);
        runOnUiThread(() -> {
            if (stageView != null) {
                stageView.setText(text);
            }
            banner.setText(text);
        });
    }

    private String versionName() {
        try {
            PackageInfo info = getPackageManager().getPackageInfo(getPackageName(), 0);
            return "v" + info.versionName + " (" + info.versionCode + ")";
        } catch (Throwable problem) {
            return "v?";
        }
    }

    /** The last lines of the log, on the screen, refreshed while the app is starting. */
    private void startLogTicker() {
        ui.post(new Runnable() {
            @Override
            public void run() {
                if (loaded || aborted) {
                    return;
                }
                String tail = lastLines(readLog(120_000), 30);
                if (logView != null) {
                    logView.setText(tail);
                    if (logScroll != null) {
                        logScroll.post(() -> logScroll.fullScroll(View.FOCUS_DOWN));
                    }
                }
                ui.postDelayed(this, 1000);
            }
        });
    }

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
