package com.youssefai.app;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.ActivityManager;
import android.app.DownloadManager;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.StateListDrawable;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.ExifInterface;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Environment;
import android.os.PowerManager;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.text.Editable;
import android.text.InputType;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.TextPaint;
import android.text.TextWatcher;
import android.text.method.LinkMovementMethod;
import android.view.inputmethod.EditorInfo;
import android.text.style.ClickableSpan;
import android.view.Gravity;
import android.view.WindowInsets;
import android.view.View;
import android.view.animation.AlphaAnimation;
import android.view.animation.Animation;
import android.view.animation.AnimationSet;
import android.view.animation.DecelerateInterpolator;
import android.view.animation.ScaleAnimation;
import android.view.animation.TranslateAnimation;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * X AI native Android app (no WebView, no external libraries).
 * Visible identity is X AI; YE is the small owner mark. The package,
 * stored session/pairing keys and server URL stay as they were so an
 * upgrade keeps the account, pairing and saved conversations.
 * First launch: name + age -> guest account -> straight into chat.
 * Phone control / pairing lives in Settings, never the first screen.
 */
public class MainActivity extends Activity {
    /**
     * Effective server endpoint: saved HTTPS endpoint first, then the
     * production endpoint injected at build time (XAI_server()_URL).
     * No production host is committed in Android source, and an
     * upgraded install keeps the endpoint it already uses.
     */
    private String server() { return Store.server(this); }

    /** True while the session captured when an async action started
     *  is still the signed-in session. Guards every late callback
     *  (chat, upload, agent approval, owner action, key save) so a
     *  logout/account switch mid-flight can never paint into, cache
     *  into, or act under the next account. */
    private boolean sessionStill(String captured) {
        return captured != null && !captured.isEmpty()
                && captured.equals(Store.session(this));
    }

    /** Low-RAM device, battery saver, or animations disabled by the
     *  user: drop infinite pulses/staggers, keep the UI instant. */
    private boolean computeReducedMotion() {
        try {
            ActivityManager am = (ActivityManager)
                    getSystemService(Context.ACTIVITY_SERVICE);
            if (am != null && (am.isLowRamDevice()
                    || am.getMemoryClass() <= 192)) return true;
            PowerManager pm = (PowerManager)
                    getSystemService(Context.POWER_SERVICE);
            if (pm != null && pm.isPowerSaveMode()) return true;
            float scale = android.provider.Settings.Global.getFloat(
                    getContentResolver(),
                    android.provider.Settings.Global.ANIMATOR_DURATION_SCALE,
                    1f);
            return scale == 0f;
        } catch (Exception e) {
            return false;
        }
    }

    /** Content column width cap for landscape/tablet: lines stay
     *  readable instead of stretching across a 2400px-wide screen. */
    private int sidePadding(int baseDp) {
        int widthDp = (int) (getResources().getDisplayMetrics().widthPixels
                / getResources().getDisplayMetrics().density);
        if (widthDp <= 640) return dp(baseDp);
        return dp(baseDp + (widthDp - 640) / 2);
    }

    private void restoreAttachmentDraft() {
        String uri = Store.attachmentUri(this);
        if (uri.isEmpty()) return;
        try {
            attachmentUri = Uri.parse(uri);
            attachmentName = Store.attachmentName(this);
            attachmentType = Store.attachmentType(this);
            attachmentSize = Store.attachmentSize(this);
            if (attachmentName.isEmpty()) attachmentName = "مرفق";
            // The grant/file may be gone after process death; verify
            // off the UI thread and drop a dead draft honestly.
            final Uri restored = attachmentUri;
            io(() -> {
                boolean readable = false;
                try (InputStream in = getContentResolver()
                        .openInputStream(restored)) {
                    readable = in != null && in.read() >= 0;
                } catch (Exception ignored) {}
                if (!readable) {
                    runOnUiThread(() -> {
                        if (restored.equals(attachmentUri)) {
                            clearAttachment();
                            toast("المرفق اللي كان جاهز ما بقاش متاح، اختاره تاني.");
                        }
                    });
                }
            });
        } catch (Exception e) {
            clearAttachment();
        }
    }

    private void persistAttachmentDraft() {
        if (attachmentUri == null) {
            Store.clearAttachmentDraft(this);
        } else {
            Store.saveAttachmentDraft(this, attachmentUri.toString(),
                    attachmentName, attachmentType, attachmentSize);
        }
    }

    /**
     * One quiet session check per process: a 401/403 means the saved
     * session really ended, so go to login with a clear message
     * instead of failing every request. Offline keeps the user in
     * chat with their cached conversations (weak-network first).
     */
    private void validateSessionOnce() {
        if (sessionChecked || Store.session(this).isEmpty()) return;
        sessionChecked = true;
        final String sessionAtStart = Store.session(this);
        io(() -> {
            try {
                JSONObject me = Api.get(server(), "/api/users/me",
                        "Bearer " + sessionAtStart);
                String mail = me.optString("email", "");
                if (mail.isEmpty()
                        && me.optString("username", "").contains("@")) {
                    mail = me.optString("username");
                }
                if (!sessionStill(sessionAtStart)) return;
                Store.saveRole(this, me.optString("effective_role", "user"));
                if (!mail.isEmpty() || me.optBoolean("is_owner", false)) {
                    Store.saveAccount(this, mail,
                            me.optBoolean("is_owner", false));
                }
            } catch (Api.ApiException e) {
                if (e.isAuthFailure()
                        && sessionAtStart.equals(Store.session(this))) {
                    runOnUiThread(() -> {
                        Store.clearSession(this);
                        OfflineCache.clear(this);
                        backStack.clear();
                        toast("جلستك انتهت، سجل دخولك تاني.");
                        showWelcome();
                    });
                }
            } catch (Exception ignored) {
                // Offline / server down: stay signed in locally.
            }
        });
    }
    // X AI 6.0 "2040" design tokens: deep-space black, electric
    // blue and cyan light, open layout with no cards/rectangles.
    // Content floats on an aurora field; only circular controls,
    // pill inputs and the glass composer keep filled shapes.
    // Token names are unchanged so no behaviour depends on them.
    // X AI design tokens, switchable Dark/Light/System. The token
    // names are historical (GREEN is the electric-blue accent); the
    // values are swapped as one palette by applyTheme(), then the
    // current screen is rebuilt so every view picks the new palette.
    private static int BG, BG2, SURFACE, CARD, CARD2, BORDER, BORDER_SOFT;
    private static int GREEN, LIME_LIGHT, GREEN_DARK, GREEN_SOFT, CYAN;
    private static int WHITE, MUTED, FAINT, DANGER, AMBER;
    private static boolean lightTheme;
    private String themeMode = "dark";  // dark | light | system

    private void applyThemePalette(boolean light) {
        lightTheme = light;
        if (light) {
            BG = Color.rgb(247, 250, 255);
            BG2 = Color.rgb(238, 245, 255);
            SURFACE = Color.rgb(255, 255, 255);
            CARD = Color.rgb(241, 246, 255);
            CARD2 = Color.rgb(226, 237, 255);
            BORDER = Color.rgb(37, 99, 235);
            BORDER_SOFT = Color.rgb(147, 197, 253);
            GREEN = Color.rgb(2, 132, 199);
            LIME_LIGHT = Color.rgb(56, 189, 248);
            GREEN_DARK = Color.rgb(29, 78, 216);
            GREEN_SOFT = Color.rgb(219, 234, 254);
            CYAN = Color.rgb(8, 145, 178);
            WHITE = Color.rgb(15, 23, 42);   // primary text on light
            MUTED = Color.rgb(71, 85, 105);
            FAINT = Color.rgb(100, 116, 139);
            DANGER = Color.rgb(220, 38, 38);
            AMBER = Color.rgb(180, 83, 9);
        } else {
            BG = Color.rgb(1, 3, 10);
            BG2 = Color.rgb(4, 12, 32);
            SURFACE = Color.rgb(8, 20, 44);
            CARD = Color.rgb(10, 26, 56);
            CARD2 = Color.rgb(16, 38, 78);
            BORDER = Color.rgb(56, 150, 248);
            BORDER_SOFT = Color.rgb(28, 74, 140);
            GREEN = Color.rgb(56, 189, 248);
            LIME_LIGHT = Color.rgb(125, 211, 252);
            GREEN_DARK = Color.rgb(37, 99, 235);
            GREEN_SOFT = Color.rgb(8, 47, 96);
            CYAN = Color.rgb(103, 232, 249);
            WHITE = Color.rgb(248, 250, 252);
            MUTED = Color.rgb(148, 163, 184);
            FAINT = Color.rgb(120, 135, 155);
            DANGER = Color.rgb(239, 68, 68);
            AMBER = Color.rgb(245, 158, 11);
        }
        // System bars follow the palette (dark icons on light).
        try {
            android.view.WindowInsetsController controller =
                    Build.VERSION.SDK_INT >= 30
                            ? getWindow().getInsetsController() : null;
            if (controller != null) {
                int mask = android.view.WindowInsetsController
                        .APPEARANCE_LIGHT_STATUS_BARS
                        | android.view.WindowInsetsController
                                .APPEARANCE_LIGHT_NAVIGATION_BARS;
                controller.setSystemBarsAppearance(light ? mask : 0, mask);
            }
        } catch (Exception ignored) {}
    }

    private boolean systemLightTheme() {
        int night = getResources().getConfiguration().uiMode
                & android.content.res.Configuration.UI_MODE_NIGHT_MASK;
        return night != android.content.res.Configuration
                .UI_MODE_NIGHT_YES;
    }

    private void loadTheme() {
        themeMode = getSharedPreferences("xai_ui", MODE_PRIVATE)
                .getString("theme_mode", "dark");
        applyThemePalette("light".equals(themeMode)
                || ("system".equals(themeMode) && systemLightTheme()));
    }

    /** Switch theme, persist it, and rebuild the visible screen. */
    private void setThemeMode(String mode) {
        themeMode = mode;
        getSharedPreferences("xai_ui", MODE_PRIVATE).edit()
                .putString("theme_mode", mode).apply();
        applyThemePalette("light".equals(mode)
                || ("system".equals(mode) && systemLightTheme()));
        reshowCurrentScreen();
    }

    private void reshowCurrentScreen() {
        switch (currentScreen) {
            case "settings": showSettings(); break;
            case "conversations": showConversations(); break;
            case "drawer": showDrawer(); break;
            case "agent": showAgentPanel(); break;
            case "owner": showOwnerPanel(); break;
            case "welcome": showWelcome(); break;
            case "voice": showVoice(false); break;
            default: showChat(); break;
        }
    }

    @Override public void onConfigurationChanged(
            android.content.res.Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        // fontScale/density are in configChanges, so Android does
        // not recreate us: every programmatic dp/sp view would keep
        // the old size until the next navigation. Rebuild the
        // current screen (draft saved first) so a system font-size
        // or display-size change applies immediately.
        boolean metricsChanged = newConfig.fontScale != lastFontScale
                || (newConfig.densityDpi != 0
                        && newConfig.densityDpi != lastDensityDpi);
        lastFontScale = newConfig.fontScale;
        if (newConfig.densityDpi != 0) {
            lastDensityDpi = newConfig.densityDpi;
        }
        boolean paletteChanged = false;
        if ("system".equals(themeMode)) {
            boolean light = systemLightTheme();
            if (light != lightTheme) {
                applyThemePalette(light);
                paletteChanged = true;
            }
        }
        if (metricsChanged || paletteChanged) {
            if (chatInput != null) {
                Store.saveDraft(this, chatInput.getText().toString());
            }
            reshowCurrentScreen();
        }
    }

    private String themeLabel() {
        return "light".equals(themeMode) ? "فاتح ☀"
                : "system".equals(themeMode) ? "حسب الجهاز ◐"
                : "غامق 🌙";
    }

    private void cycleTheme() {
        setThemeMode("dark".equals(themeMode) ? "light"
                : "light".equals(themeMode) ? "system" : "dark");
        toast("المظهر: " + themeLabel());
    }

    // Bounded background pool: 39 ad-hoc threads could all fire at
    // once (settings + voice prewarm + lists) and jank a mid-range
    // phone. Three workers keep network parallel without a storm.
    private static final ExecutorService IO =
            Executors.newFixedThreadPool(3, runnable -> {
                Thread thread = new Thread(runnable, "xai-io");
                thread.setDaemon(true);
                return thread;
            });
    private static void io(Runnable task) { IO.execute(task); }

    private LinearLayout messages;
    private ScrollView chatScroll;
    private EditText chatInput;
    private TextView typing;
    private TextView chatSubtitle;
    private TextView settingsControlStatus;
    private Button cancelWaitButton;
    private Runnable draftSaveTask;
    private final Handler uiHandler = new Handler(Looper.getMainLooper());
    // Incremented on every screen change; async results captured
    // under an older generation are dropped instead of painting
    // into whatever screen the user has since opened.
    private int screenGeneration;
    private boolean reducedMotion;
    // Last seen font scale / density: configChanges keeps the
    // activity alive for these, so onConfigurationChanged must
    // rebuild the programmatic views itself (see below).
    private float lastFontScale = 1f;
    private int lastDensityDpi;
    // The in-flight user turn, so leaving and returning to chat
    // mid-reply (or a theme/font rebuild) re-shows it instead of
    // a reply floating with no question above it.
    private String pendingUserText = "";
    // TalkBack announcement de-dup keys (digits stripped): the
    // per-second thinking/recording ticker must not be read aloud
    // every second.
    private String lastTypingAnnounce = "";
    private String lastVoiceAnnounce = "";
    private String lastVoiceState = "";
    private String typingBlinkPhase = "";
    private Runnable conversationSearchTask;
    private boolean sessionChecked;
    private boolean authBusy;
    private String lastFailedMessage = "";
    private boolean lastFailedSpeak;
    private final java.util.Set<String> actionsInFlight =
            new java.util.HashSet<>();
    private AudioFocusRequest audioFocusRequest;
    private boolean sending;
    private boolean deepThinking;
    // Bumped when the user barges in while X AI is still thinking, so
    // the late reply is discarded instead of talking over them.
    private int chatGeneration;
    private Button composerSend;
    private Button scrollDownButton;
    private Button deepChip;
    private Button webChip;
    private boolean webSearchMode;
    private Api.StreamHandle activeStream;
    private String lastModelLabel = "";
    private final List<ChatMsg> chatMsgs = new ArrayList<>();

    /** One rendered chat message with its actions and provenance. */
    private static final class ChatMsg {
        boolean mine;
        String text = "";
        String provider = "";
        String model = "";
        TextView body;
        TextView meta;
        LinearLayout wrap;
        LinearLayout actions;
    }
    private boolean voicePrewarmed;
    // Local cache of common-phrase audio (wake greeting etc.), keyed
    // by voice+settings+text, so live prompts play instantly offline
    // of a fresh server round-trip.
    // Written from IO threads (prefetch/prewarm) and read on the UI
    // thread: must be concurrent, a plain HashMap can corrupt.
    private final Map<String, File> speechFileCache =
            new ConcurrentHashMap<>();
    private final List<SeekBar> voiceSliders = new ArrayList<>();
    private LinearLayout attachmentPreview;
    private Uri attachmentUri;
    private String attachmentName = "";
    private String attachmentType = "";
    private long attachmentSize;
    private static final int PICK_ATTACHMENT = 42;
    private static final long MAX_ATTACHMENT_BYTES = 25L * 1024 * 1024;

    // Live voice / voice-note state. Permission is requested only on tap.
    private static final int MIC_PERMISSION = 41;
    private SpeechRecognizer recognizer;
    // Live voice output is the X AI server voice (POST /api/voice/speak,
    // Egyptian) played with MediaPlayer. The device/Google TTS is never
    // used, not even as a fallback.
    private MediaPlayer player;
    private boolean speaking;
    private int speechGeneration;
    private final List<String> speechQueue = new ArrayList<>();
    private final Map<Integer, File> prefetchedSpeech = new HashMap<>();
    private boolean speechContinueLive;
    private Runnable speechDone;
    // Owner-only «صوت X AI» voice section (Settings, owner only).
    private static final String VOICE_PREFS = "xai_voice_profile";
    private static final String VOICE_PROMPT =
            "أهلًا، أنا صاحب الصوت ده. بحب أتكلم على مهلي وبوضوح، "
            + "وإكس ايه آي هيقرب نبرته من نبرتي عشان الكلام يبقى طبيعي "
            + "وقريب مني. واحد، اتنين، تلاتة، أربعة، خمسة.";
    private MediaRecorder profileRecorder;
    private File profileRecordFile;
    private boolean profileRecording;
    private boolean profileHasVoice;
    private boolean profileUseMine;
    private boolean profileDeleteArmed;
    private TextView profileStatus;
    private Button profileRecordButton;
    private Button profileSampleButton;
    private Button profileDeleteButton;
    private Switch profileUseSwitch;
    private CheckBox profileConsent;
    private TextView profileStatePill;
    private LinearLayout ownerVoiceSlot;
    // User voice choice (Settings): Egyptian/Arabic, man/woman, plus
    // speed / pitch / energy. Draft values preview before saving;
    // the saved choice lives in prefs and drives every live reply.
    private static final String VOICE_CHOICE_PREFS = "xai_voice_choice";
    private String draftVoice = "eg_male";
    private float draftSpeed = 1.24f;
    private float draftPitch = 1.23f;
    private int draftEnergy = 70;
    private boolean previewingDraft;
    private String activeSpeakVoice = "eg_male";
    private boolean voiceMode;
    private boolean liveConversation;
    private boolean muted;
    private boolean listening;
    private boolean recording;
    private MediaRecorder recorder;
    private File recordFile;
    private TextView voiceStatus;
    private TextView voiceState;
    private TextView voiceCircle;
    private TextView voiceTranscript;
    private Button voiceTalkButton;
    private Button voiceRecordButton;
    private Button voiceMuteButton;
    private String pendingVoiceAction = "";
    // Screen/back state, draft and offline queue.
    private String currentScreen = "welcome";
    // True while a system picker/camera/permission/settings screen we
    // launched is in front: onPause must not stop live voice or resume
    // the wake word (microphone) behind the camera.
    private boolean externalActivityExpected;
    private int listenGeneration;
    private int recordGeneration;
    private int profileRecordGeneration;
    private int profileDeleteGeneration;
    private final List<String> backStack = new ArrayList<>();
    private boolean navigatingBack;
    private volatile boolean flushingPending;
    private ConnectivityManager.NetworkCallback networkCallback;
    private static final int CAPTURE_PHOTO = 43;
    private File cameraFile;

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        loadTheme();
        lastFontScale = getResources().getConfiguration().fontScale;
        lastDensityDpi = getResources().getConfiguration().densityDpi;
        getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        // Edge-to-edge (required look on Android 15 / target 35, and the
        // same insets handling keeps target 34 correct): transparent bars,
        // every screen root pads itself by system-bar + IME insets below.
        if (Build.VERSION.SDK_INT >= 30
                && Build.VERSION.SDK_INT < 35) {
            // Android 15 enforces edge-to-edge itself; the call is
            // deprecated/no-op there. Insets padding below is what
            // keeps content clear of the bars on every version.
            getWindow().setDecorFitsSystemWindows(false);
        }
        if (Build.VERSION.SDK_INT < 35) {
            getWindow().setStatusBarColor(Color.TRANSPARENT);
            getWindow().setNavigationBarColor(Color.TRANSPARENT);
        }
        if (Build.VERSION.SDK_INT >= 28) {
            // Draw into the Realme punch-hole area; insets below keep
            // content clear of it.
            getWindow().getAttributes().layoutInDisplayCutoutMode =
                    android.view.WindowManager.LayoutParams
                            .LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
        }
        if (Build.VERSION.SDK_INT >= 29
                && Build.VERSION.SDK_INT < 35) {
            getWindow().setNavigationBarContrastEnforced(false);
            getWindow().setStatusBarContrastEnforced(false);
        }
        reducedMotion = computeReducedMotion();
        registerPredictiveBack();
        restoreAttachmentDraft();
        registerConnectivityFlush();
        if (savedInstanceState != null) {
            deepThinking = savedInstanceState.getBoolean("deep", false);
            String cam = savedInstanceState.getString("camera_file", "");
            if (!cam.isEmpty()) cameraFile = new File(cam);
        }
        if (Store.session(this).isEmpty() || Store.name(this).isEmpty()) {
            showWelcome();
        } else if (!handleWakeIntent(getIntent())) {
            validateSessionOnce();
            String restored = savedInstanceState == null ? "chat"
                    : savedInstanceState.getString("screen", "chat");
            if ("settings".equals(restored)) showSettings();
            else if ("conversations".equals(restored)) showConversations();
            else if ("drawer".equals(restored)) showDrawer();
            else showChat();
        }
    }

    /** Pad every screen root by status/nav-bar and keyboard insets so
     *  nothing hides under the bars on Android 15 edge-to-edge, while
     *  keeping each screen's own padding. */
    @Override public void setContentView(View view) {
        super.setContentView(view);
        if (view == null) return;
        if (view instanceof ScrollView) {
            ((ScrollView) view).setClipToPadding(false);
        }
        final int baseL = view.getPaddingLeft();
        final int baseT = view.getPaddingTop();
        final int baseR = view.getPaddingRight();
        final int baseB = view.getPaddingBottom();
        view.setOnApplyWindowInsetsListener((v, insets) -> {
            int top, bottom, left, right;
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets bars = insets.getInsets(
                        WindowInsets.Type.systemBars()
                                | WindowInsets.Type.displayCutout()
                                | WindowInsets.Type.mandatorySystemGestures());
                android.graphics.Insets ime = insets.getInsets(
                        WindowInsets.Type.ime());
                top = bars.top; left = bars.left; right = bars.right;
                bottom = Math.max(bars.bottom, ime.bottom);
            } else {
                top = insets.getSystemWindowInsetTop();
                bottom = insets.getSystemWindowInsetBottom();
                left = insets.getSystemWindowInsetLeft();
                right = insets.getSystemWindowInsetRight();
            }
            v.setPadding(baseL + left, baseT + top,
                    baseR + right, baseB + bottom);
            return insets;
        });
        view.requestApplyInsets();
    }

    @Override protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putString("screen", currentScreen);
        out.putBoolean("deep", deepThinking);
        if (cameraFile != null) out.putString("camera_file",
                cameraFile.getAbsolutePath());
        if (chatInput != null) {
            Store.saveDraft(this, chatInput.getText().toString());
        }
    }

    /** Track screens so Back walks back instead of exiting the app. */
    private void enterScreen(String screen) {
        screenGeneration++;
        if (!"agent".equals(screen)) stopAgentAutoRefresh();
        if ("chat".equals(screen) || "welcome".equals(screen)) {
            // Roots: Back from chat leaves the app, so a history of
            // drawer/settings/chat loops must not pile up and then
            // resurface one stale screen at a time.
            backStack.clear();
        } else if (!navigatingBack && !screen.equals(currentScreen)) {
            backStack.add(currentScreen);
            if (backStack.size() > 20) backStack.remove(0);
        }
        navigatingBack = false;
        currentScreen = screen;
    }

    /** Android 15 (target 35) predictive back: onBackPressed() is no
     *  longer called, so register the platform callback (API 33+) and
     *  route both paths through handleBack(). Without this, Back
     *  would exit the app from every screen on Android 15. */
    private void registerPredictiveBack() {
        if (Build.VERSION.SDK_INT < 33) return;
        getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT,
                this::handleBack);
    }

    @Override public void onBackPressed() { handleBack(); }

    private void handleBack() {
        if ("welcome".equals(currentScreen) || "chat".equals(currentScreen)) {
            moveTaskToBack(true);
            return;
        }
        if (voiceMode) stopVoice();
        String previous = backStack.isEmpty() ? "chat"
                : backStack.remove(backStack.size() - 1);
        navigatingBack = true;
        if ("settings".equals(previous)) showSettings();
        else if ("conversations".equals(previous)) showConversations();
        else if ("drawer".equals(previous)) showDrawer();
        else if ("agent".equals(previous)) showAgentPanel();
        else if ("owner".equals(previous) && Store.isAdminOrOwner(this)) showOwnerPanel();
        else showChat();
    }

    @Override protected void onResume() {
        super.onResume();
        externalActivityExpected = false;
        reducedMotion = computeReducedMotion();
        updateConnectionSubtitle();
        if ("settings".equals(currentScreen)
                && settingsControlStatus != null) {
            refreshSettings(settingsControlStatus);
        }
        flushPending();
    }

    /** When the connection returns, send queued offline messages. */
    private void registerConnectivityFlush() {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return;
            networkCallback = new ConnectivityManager.NetworkCallback() {
                @Override public void onAvailable(Network network) {
                    runOnUiThread(() -> {
                        updateConnectionSubtitle();
                        flushPending();
                    });
                }
                @Override public void onLost(Network network) {
                    runOnUiThread(() -> updateConnectionSubtitle());
                }
                @Override public void onCapabilitiesChanged(
                        Network network, NetworkCapabilities caps) {
                    runOnUiThread(() -> updateConnectionSubtitle());
                }
            };
            cm.registerNetworkCallback(new NetworkRequest.Builder()
                    .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .build(), networkCallback);
        } catch (Exception ignored) {}
    }

    private NetworkCapabilities activeCaps() {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return null;
            Network network = cm.getActiveNetwork();
            return network == null ? null
                    : cm.getNetworkCapabilities(network);
        } catch (Exception e) {
            return null;
        }
    }

    private boolean isOnline() {
        NetworkCapabilities caps = activeCaps();
        return caps != null && caps.hasCapability(
                NetworkCapabilities.NET_CAPABILITY_INTERNET);
    }

    private boolean isMeteredOrWeak() {
        NetworkCapabilities caps = activeCaps();
        if (caps == null) return true;
        if (!caps.hasCapability(
                NetworkCapabilities.NET_CAPABILITY_NOT_METERED)) return true;
        int downKbps = caps.getLinkDownstreamBandwidthKbps();
        return downKbps > 0 && downKbps < 1500;
    }

    /** Honest header status instead of a permanent "متصل". */
    private void updateConnectionSubtitle() {
        if (chatSubtitle == null) return;
        int pending = OfflineCache.pendingCount(this);
        String text;
        int color;
        if (!isOnline()) {
            text = "● من غير نت · X AI 7.10"
                    + (pending > 0 ? " · " + pending + " في الانتظار" : "");
            color = AMBER;
        } else if (isMeteredOrWeak()) {
            text = "● نت ضعيف/محدود · X AI 7.10"
                    + (pending > 0 ? " · بنبعت المحفوظ…" : "");
            color = AMBER;
        } else {
            text = "● متصل · X AI 7.10";
            color = GREEN;
        }
        if (lastModelLabel.isEmpty()) {
            lastModelLabel = getSharedPreferences("xai_ui", MODE_PRIVATE)
                    .getString("last_model", "");
        }
        if (!lastModelLabel.isEmpty()) {
            text = text + " · " + lastModelLabel;
        }
        if (!text.equals(chatSubtitle.getText().toString())) {
            chatSubtitle.setText(text);
            chatSubtitle.setTextColor(color);
        }
    }

    /** Send queued offline text messages in order; stop at first failure. */
    private void flushPending() {
        final String sessionAtStart = Store.session(this);
        if (flushingPending || sessionAtStart.isEmpty()) return;
        if (OfflineCache.pendingCount(this) == 0) return;
        flushingPending = true;
        io(() -> {
            try {
                while (sessionStill(sessionAtStart)) {
                    JSONArray queue = OfflineCache.pending(this);
                    if (queue.length() == 0) break;
                    JSONObject item = queue.optJSONObject(0);
                    if (item == null) break;
                    if (!OfflineCache.pendingDue(item)) break;
                    String text = item.optString("text", "");
                    long cid = item.optLong("conversation_id", 0);
                    JSONObject body = new JSONObject().put("message", text);
                    if (cid > 0) body.put("conversation_id", cid);
                    JSONObject reply = Api.post(server(), "/api/chat", body,
                            "Bearer " + sessionAtStart);
                    // Logged out / switched account while sending:
                    // never re-fill the just-cleared offline cache.
                    if (!sessionStill(sessionAtStart)) break;
                    long newCid = reply.optLong("conversation_id", cid);
                    if (Store.conversationId(this) == 0 && newCid > 0) {
                        Store.setConversationId(this, newCid);
                    }
                    String answer = reply.optString("answer", "");
                    OfflineCache.appendMessage(this, newCid, "user", text);
                    if (!answer.isEmpty()) {
                        OfflineCache.appendMessage(this, newCid,
                                "assistant", answer);
                    }
                    OfflineCache.removePending(this, item.optString("id", ""));
                    final String shownAnswer = answer;
                    runOnUiThread(() -> {
                        if ("chat".equals(currentScreen) && !voiceMode
                                && messages != null && !shownAnswer.isEmpty()) {
                            addBubble(shownAnswer, false);
                        }
                        if (OfflineCache.pendingCount(this) == 0) {
                            setTyping("");
                        }
                    });
                }
            } catch (Exception ignored) {
                if (!sessionStill(sessionAtStart)) return;
                // Still offline / server down: keep the queue, back off
                // exponentially instead of retrying on every resume.
                JSONArray queue = OfflineCache.pending(this);
                JSONObject head = queue.optJSONObject(0);
                if (head != null) {
                    OfflineCache.markPendingFailed(this,
                            head.optString("id", ""));
                }
            } finally {
                flushingPending = false;
                runOnUiThread(this::updateConnectionSubtitle);
            }
        });
    }

    /** Full logout: server session end + phone-control stop (best
     *  effort), then local unpair, wake-word stop, voice stop and
     *  clearing the conversation, draft and offline cache. Local
     *  logout always happens, even with no connection. */
    private void logout(Button button) {
        if (button != null) {
            button.setEnabled(false);
            button.setText("بيتسجل الخروج…");
        }
        final String session = Store.session(this);
        io(() -> {
            boolean serverOk = false;
            try {
                try {
                    Api.post(server(), "/api/phone/stop",
                            new JSONObject().put("stopped", true),
                            "Bearer " + session);
                } catch (Exception ignored) {}
                Api.post(server(), "/api/users/logout", new JSONObject(),
                        "Bearer " + session);
                serverOk = true;
            } catch (Exception ignored) {}
            final boolean ok = serverOk;
            runOnUiThread(() -> {
                chatGeneration++;
                sending = false;
                if (activeStream != null) {
                    activeStream.cancel();
                    activeStream = null;
                }
                stopVoice();
                stopSpeech();
                WakeWordService.stop(this);
                Store.setWakeWordEnabled(this, false);
                Store.unpair(this);
                Store.clearSession(this);
                Store.saveDraft(this, "");
                OfflineCache.clear(this);
                clearAttachment();
                backStack.clear();
                toast(ok ? "اتسجل خروجك من السيرفر والتليفون."
                        : "اتسجل خروجك من التليفون. السيرفر ما ردش، "
                                + "فالجلسة هناك هتنتهي لوحدها.");
                showWelcome();
            });
        });
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (!Store.session(this).isEmpty() && !Store.name(this).isEmpty()) {
            handleWakeIntent(intent);
        }
    }

    /** Wake word heard anywhere: open live, greet out loud, then listen
     *  for the request (or run the request said in the same breath). */
    private boolean handleWakeIntent(Intent intent) {
        if (intent == null || !intent.getBooleanExtra(
                WakeWordService.EXTRA_WAKE, false)) return false;
        String command = intent.getStringExtra(WakeWordService.EXTRA_COMMAND);
        intent.removeExtra(WakeWordService.EXTRA_WAKE);
        intent.removeExtra(WakeWordService.EXTRA_COMMAND);
        muted = false;
        showVoice(false);
        liveConversation = true;
        setVoiceStatus("أهلًا عايز إيه؟");
        if (voiceTranscript != null) {
            voiceTranscript.setText(command == null || command.trim().isEmpty()
                    ? "" : "انت: " + command.trim());
        }
        speakWakeGreeting(command == null ? "" : command.trim());
        return true;
    }

    private void speakWakeGreeting(String command) {
        // Greeting in the X AI server voice too; never the device voice.
        Runnable next = () -> {
            if (!voiceMode || !liveConversation) return;
            if (command.isEmpty()) {
                setVoiceStatus("سامعك، اتكلم.");
                ensureMicPermission("live");
            } else {
                sendChatMessage(command, true);
            }
        };
        speak("أهلًا عايز إيه؟", false, next);
    }

    // ------------------------------------------------------------- welcome
    private void showWelcome() {
        enterScreen("welcome");
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(sidePadding(24), dp(28), sidePadding(24), dp(32));

        // Hero: glowing X mark, wordmark, one clear promise.
        int heroDp = getResources().getDisplayMetrics().heightPixels
                / getResources().getDisplayMetrics().density < 640
                ? 104 : 144;
        FrameLayout heroIcon = new FrameLayout(this);
        decorative(heroIcon);
        View glow = new View(this);
        glow.setBackground(gradient(new int[]{GREEN_SOFT, BG2, BG},
                GradientDrawable.Orientation.TL_BR, dp(999), 0, 0));
        heroIcon.addView(glow,
                new FrameLayout.LayoutParams(dp(heroDp), dp(heroDp)));
        View orbit = new View(this);
        orbit.setBackground(gradient(new int[]{Color.TRANSPARENT,
                Color.TRANSPARENT}, GradientDrawable.Orientation.TL_BR,
                dp(999), dp(1), BORDER));
        FrameLayout.LayoutParams orbitParams =
                new FrameLayout.LayoutParams(dp((int) (heroDp * 0.92f)), dp((int) (heroDp * 0.92f)));
        orbitParams.gravity = Gravity.CENTER;
        heroIcon.addView(orbit, orbitParams);
        pulseView(orbit, 1.08f, 2400);
        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        FrameLayout.LayoutParams iconParams =
                new FrameLayout.LayoutParams(dp((int) (heroDp * 0.75f)), dp((int) (heroDp * 0.75f)));
        iconParams.gravity = Gravity.CENTER;
        heroIcon.addView(icon, iconParams);
        root.addView(heroIcon,
                new LinearLayout.LayoutParams(dp(heroDp), dp(heroDp)));
        pulseView(heroIcon, 1.04f, 1800);

        TextView wordmark = text("X AI", 48, WHITE, true);
        heading(wordmark);
        wordmark.setGravity(Gravity.CENTER);
        wordmark.setPadding(0, dp(8), 0, 0);
        wordmark.setLetterSpacing(0.06f);
        root.addView(wordmark, match());
        TextView ownerMark = pill("X AI 7.10 · YE علامة صاحب المشروع", GREEN, GREEN_SOFT);
        LinearLayout ownerRow = row(Gravity.CENTER);
        ownerRow.addView(ownerMark);
        root.addView(ownerRow, match());
        TextView welcomeLine = text(
                "ذكاء من 2040، بيتكلم مصري. اسأل، اتكلم لايف، "
                + "واعمل ألعاب وتطبيقات وفيديوهات من مكان واحد.",
                17, MUTED, false);
        welcomeLine.setGravity(Gravity.CENTER);
        root.addView(welcomeLine, match());

        LinearLayout features = row(Gravity.CENTER);
        features.addView(pill("💬 شات ذكي", WHITE, CARD));
        features.addView(spacer(dp(8)));
        features.addView(pill("🎙 لايف مصري", WHITE, CARD));
        features.addView(spacer(dp(8)));
        features.addView(pill("🎮 إنشاء", WHITE, CARD));
        // Pills must scroll, not clip, on narrow screens / big fonts.
        android.widget.HorizontalScrollView featuresScroll =
                new android.widget.HorizontalScrollView(this);
        featuresScroll.setHorizontalScrollBarEnabled(false);
        featuresScroll.addView(features);
        root.addView(featuresScroll, match());

        if (server().isEmpty()) {
            root.addView(endpointCard(true), match());
        }

        // Quick start card: name + age, straight into chat.
        LinearLayout quick = card();
        quick.addView(sectionHeader("⚡", "ابدأ على طول",
                "اسمك وسنك بس، وندخل على الشات فورًا."));
        EditText name = input("اسمك إيه؟", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_FLAG_CAP_WORDS);
        name.setAutofillHints(View.AUTOFILL_HINT_NAME);
        name.setImeOptions(EditorInfo.IME_ACTION_NEXT);
        EditText age = input("سنك كام؟", InputType.TYPE_CLASS_NUMBER);
        age.setImeOptions(EditorInfo.IME_ACTION_DONE);
        quick.addView(name, match());
        quick.addView(age, match());
        Button start = primaryButton("ابدأ الشات ←");
        quick.addView(start, match());
        TextView error = text("", 14, DANGER, false);
        error.setGravity(Gravity.CENTER);
        // Validation/auth errors must reach TalkBack, not just eyes.
        error.setAccessibilityLiveRegion(
                View.ACCESSIBILITY_LIVE_REGION_POLITE);
        quick.addView(error, match());
        root.addView(quick, match());

        Runnable startGuest = () -> {
            if (authBusy) return;
            if (server().isEmpty()) {
                error.setText("اكتب رابط السيرفر HTTPS الأول فوق.");
                shake(name);
                return;
            }
            String n = name.getText().toString().trim();
            int a;
            try { a = Integer.parseInt(age.getText().toString().trim()); }
            catch (Exception e) { a = 0; }
            if (n.length() < 2) { error.setText("اكتب اسمك الأول"); shake(name); return; }
            if (a < 5 || a > 120) { error.setText("اكتب سن صحيح"); shake(age); return; }
            final int ageValue = a;
            authBusy = true;
            start.setEnabled(false);
            start.setText("لحظة… بنجهز حسابك");
            io(() -> {
                try {
                    JSONObject body = new JSONObject().put("name", n).put("age", ageValue);
                    JSONObject reply = Api.post(server(), "/api/users/guest", body, "");
                    Store.saveSession(this, reply.getString("token"));
                    Store.saveProfile(this, reply.optString("display_name", n), ageValue);
                    runOnUiThread(() -> {
                        authBusy = false;
                        sessionChecked = true;
                        showChat();
                    });
                } catch (Exception e) {
                    runOnUiThread(() -> {
                        authBusy = false;
                        start.setEnabled(true);
                        start.setText("ابدأ الشات ←");
                        error.setText(authErrorText(e));
                    });
                }
            });
        };
        start.setOnClickListener(v -> startGuest.run());
        age.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                startGuest.run();
                return true;
            }
            return false;
        });

        // Account card: عندي حساب / حساب جديد.
        LinearLayout account = card();
        account.addView(sectionHeader("👤", "عندك حساب؟",
                "سجل بإيميلك عشان حسابك ومحادثاتك يفضلوا ثابتين. "
                + "لو إيميلك هو إيميل المالك هتظهر لك لوحة المالك."));
        addAccountForms(account, error);
        root.addView(account, match());

        LinearLayout privacy = card();
        privacy.addView(sectionHeader("🔒", "خصوصيتك",
                "إدارة خدمة X AI (صاحب المشروع) قد تطلع على حسابك "
                + "ومحادثاتك لأغراض التشغيل والأمان والدعم، "
                + "وكل اطلاع من الإدارة بيتسجل."));
        root.addView(privacy, match());
        TextView foot = text("X AI · YE", 12, FAINT, true);
        foot.setGravity(Gravity.CENTER);
        root.addView(foot, match());

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        stagger(root);
    }

    /** Two clear choices: «عندي حساب» (email+password) or «حساب جديد»
     *  (email+password+name+age). Used on welcome and in Settings. */
    private void addAccountForms(LinearLayout root, TextView error) {
        LinearLayout segment = row(Gravity.CENTER);
        segment.setPadding(dp(5), dp(5), dp(5), dp(5));
        segment.setBackgroundColor(Color.TRANSPARENT);
        Button haveAccount = segmentButton("عندي حساب");
        Button newAccount = segmentButton("حساب جديد");
        segment.addView(haveAccount, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        segment.addView(newAccount, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        root.addView(segment, match());

        LinearLayout loginForm = column();
        EditText loginEmail = input("الإيميل", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        EditText loginPassword = input("كلمة السر",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        loginEmail.setAutofillHints(View.AUTOFILL_HINT_EMAIL_ADDRESS);
        loginEmail.setImeOptions(EditorInfo.IME_ACTION_NEXT);
        loginPassword.setAutofillHints(View.AUTOFILL_HINT_PASSWORD);
        loginPassword.setImeOptions(EditorInfo.IME_ACTION_DONE);
        Button login = primaryButton("دخول");
        loginForm.addView(loginEmail, match());
        loginForm.addView(passwordRow(loginPassword), match());
        loginForm.addView(login, match());
        loginForm.setVisibility(View.GONE);
        root.addView(loginForm, match());

        LinearLayout registerForm = column();
        EditText regEmail = input("الإيميل", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        EditText regPassword = input("كلمة السر (8 حروف على الأقل)",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        EditText regName = input("اسمك إيه؟", InputType.TYPE_CLASS_TEXT);
        EditText regAge = input("سنك كام؟", InputType.TYPE_CLASS_NUMBER);
        regEmail.setAutofillHints(View.AUTOFILL_HINT_EMAIL_ADDRESS);
        regEmail.setImeOptions(EditorInfo.IME_ACTION_NEXT);
        regPassword.setAutofillHints("newPassword");
        regPassword.setImeOptions(EditorInfo.IME_ACTION_NEXT);
        regName.setAutofillHints(View.AUTOFILL_HINT_NAME);
        regName.setImeOptions(EditorInfo.IME_ACTION_NEXT);
        regAge.setImeOptions(EditorInfo.IME_ACTION_DONE);
        Button register = primaryButton("إنشاء حسابي والدخول");
        registerForm.addView(regEmail, match());
        registerForm.addView(passwordRow(regPassword), match());
        registerForm.addView(regName, match());
        registerForm.addView(regAge, match());
        registerForm.addView(register, match());
        registerForm.setVisibility(View.GONE);
        root.addView(registerForm, match());

        Runnable selectLogin = () -> {
            styleSegment(haveAccount, true);
            styleSegment(newAccount, false);
            loginForm.setVisibility(View.VISIBLE);
            registerForm.setVisibility(View.GONE);
            animateIn(loginForm, 0);
        };
        Runnable selectRegister = () -> {
            styleSegment(haveAccount, false);
            styleSegment(newAccount, true);
            registerForm.setVisibility(View.VISIBLE);
            loginForm.setVisibility(View.GONE);
            animateIn(registerForm, 0);
        };
        haveAccount.setOnClickListener(v -> selectLogin.run());
        newAccount.setOnClickListener(v -> selectRegister.run());
        // Default to the login form instead of two dead buttons.
        styleSegment(haveAccount, true);
        styleSegment(newAccount, false);
        loginForm.setVisibility(View.VISIBLE);
        login.setOnClickListener(v -> emailAuth("/api/users/login",
                loginEmail, loginPassword, null, null, error, login));
        register.setOnClickListener(v -> emailAuth("/api/users/register",
                regEmail, regPassword, regName, regAge, error, register));
        loginPassword.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                emailAuth("/api/users/login", loginEmail, loginPassword,
                        null, null, error, login);
                return true;
            }
            return false;
        });
        regAge.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                emailAuth("/api/users/register", regEmail, regPassword,
                        regName, regAge, error, register);
                return true;
            }
            return false;
        });
    }

    /** Password field + show/hide eye, one row. */
    private LinearLayout passwordRow(EditText field) {
        LinearLayout row = row(Gravity.CENTER_VERTICAL);
        row.addView(field, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        row.addView(spacer(dp(8)));
        Button eye = roundButton("👁", WHITE, CARD2, 17);
        eye.setContentDescription("إظهار كلمة السر");
        eye.setOnClickListener(v -> {
            boolean hidden = (field.getInputType()
                    & InputType.TYPE_TEXT_VARIATION_PASSWORD) != 0
                    && (field.getInputType()
                            & InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD)
                            == 0;
            field.setInputType(InputType.TYPE_CLASS_TEXT
                    | (hidden
                            ? InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                            : InputType.TYPE_TEXT_VARIATION_PASSWORD));
            field.setSelection(field.getText().length());
            eye.setText(hidden ? "🙈" : "👁");
            eye.setSelected(hidden);
            eye.setContentDescription(hidden
                    ? "إخفاء كلمة السر" : "إظهار كلمة السر");
        });
        row.addView(eye, new LinearLayout.LayoutParams(dp(48), dp(48)));
        return row;
    }

    private String authErrorText(Exception e) {
        if (e instanceof Api.ApiException
                && ((Api.ApiException) e).status == 401) {
            return "الإيميل أو كلمة السر مش صح. راجعهم وحاول تاني.";
        }
        if (e instanceof IOException) {
            return "معرفناش نوصل للسيرفر. اتأكد من النت وحاول تاني، "
                    + "حسابك ومحادثاتك زي ما هما.";
        }
        return "ما نفعش: " + e.getMessage();
    }

    /** Email register/login; owner email (OWNER_EMAILS) unlocks the panel. */
    private void emailAuth(String path, EditText emailField,
                           EditText passwordField, EditText nameField,
                           EditText ageField, TextView error,
                           Button button) {
        if (authBusy) return;
        if (server().isEmpty()) {
            error.setText("اكتب رابط السيرفر HTTPS الأول.");
            return;
        }
        String email = emailField.getText().toString().trim()
                .toLowerCase(Locale.ROOT);
        String password = passwordField.getText().toString();
        int at = email.indexOf('@');
        if (at < 1 || email.indexOf('.', at) < at + 2
                || email.endsWith(".") || email.contains(" ")) {
            error.setText("اكتب إيميل صحيح"); shake(emailField); return;
        }
        if (password.length() < 8) {
            error.setText("كلمة السر لازم 8 حروف على الأقل");
            shake(passwordField);
            return;
        }
        String displayName = nameField == null ? ""
                : nameField.getText().toString().trim();
        int ageValue = 0;
        if (nameField != null) {
            if (displayName.length() < 2) {
                error.setText("اكتب اسمك الأول"); return;
            }
            try { ageValue = Integer.parseInt(
                    ageField.getText().toString().trim()); }
            catch (Exception e) { ageValue = 0; }
            if (ageValue < 5 || ageValue > 120) {
                error.setText("اكتب سن صحيح"); return;
            }
        }
        final int ageFinal = ageValue;
        final String previousSession = Store.session(this);
        String label = button.getText().toString();
        authBusy = true;
        button.setEnabled(false);
        button.setText("لحظة…");
        io(() -> {
            try {
                JSONObject body = new JSONObject()
                        .put("username", email).put("password", password);
                if (!displayName.isEmpty()) {
                    body.put("display_name", displayName).put("age", ageFinal);
                }
                JSONObject reply = Api.post(server(), path, body, "");
                if (!reply.has("token")) {
                    runOnUiThread(() -> {
                        authBusy = false;
                        button.setEnabled(true); button.setText(label);
                        error.setText("اتعمل الحساب. افتح إيميلك ودوس رابط "
                                + "التأكيد، وبعدين سجل دخول.");
                    });
                    return;
                }
                String newToken = reply.getString("token");
                Store.saveSession(this, newToken);
                if (!previousSession.isEmpty()
                        && !previousSession.equals(newToken)) {
                    // Account switch from Settings: the previous
                    // account's cached conversations, pending queue,
                    // draft and attachment must not leak into the
                    // new account.
                    OfflineCache.clear(this);
                    Store.setConversationId(this, 0);
                    Store.saveDraft(this, "");
                    Store.clearAttachmentDraft(this);
                    runOnUiThread(() -> {
                        attachmentUri = null;
                        attachmentName = "";
                        attachmentType = "";
                        attachmentSize = 0;
                        backStack.clear();
                    });
                }
                String display = reply.optString("display_name", "");
                if (display.isEmpty()) display = email.split("@")[0];
                Store.saveProfile(this, display,
                        reply.optInt("age", ageFinal > 0 ? ageFinal : Store.age(this)));
                Store.saveAccount(this, email, reply.optBoolean("is_owner", false));
                Store.saveRole(this, reply.optString("effective_role", "user"));
                runOnUiThread(() -> {
                    authBusy = false;
                    sessionChecked = true;
                    toast(Store.isOwner(this)
                            ? "أهلًا بيك يا صاحب المشروع 👑"
                            : "تمام، سجلت دخول");
                    showChat();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    authBusy = false;
                    button.setEnabled(true); button.setText(label);
                    error.setText(authErrorText(e));
                });
            }
        });
    }

    // ---------------------------------------------------------------- chat
    private void showChat() {
        enterScreen("chat");
        voiceMode = false;
        LinearLayout root = column();
        root.setBackground(screenBg());

        // Header: X mark with presence dot, title + live status,
        // quiet round touch targets for conversations / new / settings.
        LinearLayout header = row(Gravity.CENTER_VERTICAL);
        header.setPadding(sidePadding(14), dp(10), sidePadding(14), dp(8));
        FrameLayout avatar = new FrameLayout(this);
        decorative(avatar);
        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        avatar.addView(icon, new FrameLayout.LayoutParams(dp(42), dp(42)));
        View presence = new View(this);
        presence.setBackground(gradient(new int[]{GREEN, GREEN},
                GradientDrawable.Orientation.LEFT_RIGHT, dp(999), dp(2), BG));
        FrameLayout.LayoutParams dotParams =
                new FrameLayout.LayoutParams(dp(13), dp(13));
        dotParams.gravity = Gravity.BOTTOM | Gravity.END;
        avatar.addView(presence, dotParams);
        header.addView(avatar, new LinearLayout.LayoutParams(dp(44), dp(44)));
        LinearLayout titleBox = column();
        titleBox.setPadding(dp(10), 0, dp(10), 0);
        TextView title = text("X AI", 20, WHITE, true);
        heading(title);
        title.setSingleLine(true);
        title.setEllipsize(android.text.TextUtils.TruncateAt.END);
        title.setPadding(0, 0, 0, 0);
        titleBox.addView(title);
        chatSubtitle = text("● متصل · X AI 7.10", 12, GREEN, true);
        chatSubtitle.setSingleLine(true);
        chatSubtitle.setEllipsize(
                android.text.TextUtils.TruncateAt.END);
        chatSubtitle.setPadding(0, 0, 0, 0);
        chatSubtitle.setAccessibilityLiveRegion(
                View.ACCESSIBILITY_LIVE_REGION_POLITE);
        titleBox.addView(chatSubtitle);
        header.addView(titleBox, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button conversations = iconButton("☰", "القائمة الجانبية");
        conversations.setOnClickListener(v -> showDrawer());
        header.addView(conversations,
                new LinearLayout.LayoutParams(dp(48), dp(48)));
        Button newChat = iconButton("＋", "محادثة جديدة");
        newChat.setOnClickListener(v -> {
            if (!canSwitchConversation()) return;
            Store.setConversationId(this, 0);
            showChat();
        });
        LinearLayout.LayoutParams newParams =
                new LinearLayout.LayoutParams(dp(48), dp(48));
        newParams.setMargins(dp(7), 0, dp(7), 0);
        header.addView(newChat, newParams);
        Button theme = iconButton(lightTheme ? "🌙" : "☀",
                "المظهر: " + themeLabel());
        theme.setOnClickListener(v -> cycleTheme());
        header.addView(theme, new LinearLayout.LayoutParams(dp(48), dp(48)));
        Button settings = iconButton("⚙", "الإعدادات");
        settings.setOnClickListener(v -> showSettings());
        header.addView(settings, new LinearLayout.LayoutParams(dp(48), dp(48)));
        root.addView(header);
        root.addView(divider());

        chatScroll = new ScrollView(this);
        chatScroll.setFillViewport(true);
        chatScroll.setSmoothScrollingEnabled(true);
        messages = column();
        messages.setPadding(sidePadding(14), dp(10), sidePadding(14), dp(10));
        chatScroll.addView(messages);
        FrameLayout chatFrame = new FrameLayout(this);
        chatFrame.addView(chatScroll, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        scrollDownButton = roundButton("↓", WHITE, CARD2, 20);
        scrollDownButton.setContentDescription("انزل لآخر رسالة");
        scrollDownButton.setVisibility(View.GONE);
        scrollDownButton.setElevation(dp(10));
        scrollDownButton.setOnClickListener(v -> scrollChatToBottom(true));
        FrameLayout.LayoutParams fabParams =
                new FrameLayout.LayoutParams(dp(48), dp(48));
        fabParams.gravity = Gravity.BOTTOM | Gravity.END;
        fabParams.setMargins(dp(12), dp(12), dp(12), dp(12));
        chatFrame.addView(scrollDownButton, fabParams);
        chatScroll.setOnScrollChangeListener((v, x, y, ox, oy) -> {
            if (scrollDownButton != null) {
                scrollDownButton.setVisibility(
                        chatScroll.canScrollVertically(1)
                                ? View.VISIBLE : View.GONE);
            }
        });
        root.addView(chatFrame, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1));

        typing = pill("", MUTED, SURFACE);
        typing.setVisibility(View.GONE);
        // Long status text wraps instead of clipping at big font
        // sizes; announcements are de-duped in setTyping (the
        // per-second ticker is not read aloud every second).
        typing.setSingleLine(false);
        typing.setMaxLines(3);
        typing.setEllipsize(android.text.TextUtils.TruncateAt.END);
        typing.setMinHeight(dp(48));
        typing.setFocusable(true);
        typing.setAccessibilityLiveRegion(
                View.ACCESSIBILITY_LIVE_REGION_NONE);
        typing.setOnClickListener(v -> {
            // Tapping the pending/offline status retries right now.
            if (OfflineCache.pendingCount(this) > 0) {
                OfflineCache.retryPendingNow(this);
                setTyping("⏳ بنحاول نبعت المحفوظ دلوقتي…");
                flushPending();
            }
        });
        LinearLayout typingRow = row(Gravity.CENTER_VERTICAL);
        typingRow.setPadding(sidePadding(16), dp(2), sidePadding(16), dp(2));
        typingRow.addView(typing, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        cancelWaitButton = secondaryButton("وقف الانتظار");
        cancelWaitButton.setTextSize(13);
        cancelWaitButton.setVisibility(View.GONE);
        cancelWaitButton.setOnClickListener(v -> stopSending());
        typingRow.addView(cancelWaitButton);
        root.addView(typingRow);

        attachmentPreview = row(Gravity.CENTER_VERTICAL);
        attachmentPreview.setVisibility(View.GONE);
        LinearLayout.LayoutParams previewParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        previewParams.setMargins(sidePadding(12), dp(6), sidePadding(12), 0);
        attachmentPreview.setLayoutParams(previewParams);
        root.addView(attachmentPreview);
        refreshAttachmentPreview();
        root.addView(toolsChipsRow(), match());

        // Composer: grey rounded bar, + menu, mic, writing box, and a
        // blue live/send circle (live when empty, send when typing).
        LinearLayout bar = row(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(7), dp(7), dp(7), dp(7));
        bar.setBackground(gradient(new int[]{CARD2, SURFACE},
                GradientDrawable.Orientation.LEFT_RIGHT, dp(999), dp(1), BORDER));
        bar.setElevation(dp(18));
        LinearLayout.LayoutParams barParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        barParams.setMargins(sidePadding(12), dp(8), sidePadding(12), dp(10));
        bar.setLayoutParams(barParams);
        Button attach = roundButton("＋", WHITE, CARD2, 26);
        attach.setContentDescription("كاميرا وصور وملفات وإضافات وتفكير أعمق");
        attach.setOnClickListener(v -> showPlusMenu());
        bar.addView(attach, new LinearLayout.LayoutParams(dp(48), dp(48)));
        Button mic = roundButton("🎙", WHITE, CARD2, 19);
        mic.setContentDescription("محادثة صوتية لايف وتسجيل ريكورد");
        mic.setOnClickListener(v -> showVoice());
        LinearLayout.LayoutParams micParams =
                new LinearLayout.LayoutParams(dp(48), dp(48));
        micParams.setMargins(dp(6), 0, dp(6), 0);
        bar.addView(mic, micParams);
        chatInput = input("اسأل X AI…", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        chatInput.setSingleLine(false);
        chatInput.setMaxLines(4);
        chatInput.setBackgroundColor(Color.TRANSPARENT);
        chatInput.setPadding(dp(6), dp(10), dp(6), dp(10));
        bar.addView(chatInput, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button send = roundButton("≋", Color.WHITE, GREEN, 24);
        composerSend = send;
        send.setContentDescription("محادثة لايف");
        send.setElevation(dp(6));
        send.setOnClickListener(v -> {
            v.performHapticFeedback(
                    android.view.HapticFeedbackConstants.KEYBOARD_TAP);
            if (sending) stopSending();
            else if (chatInput.getText().toString().trim().isEmpty()
                    && attachmentUri == null) showVoice();
            else sendMessage();
        });
        String draft = Store.draft(this);
        if (!draft.isEmpty()) {
            chatInput.setText(draft);
            chatInput.setSelection(draft.length());
        }
        chatInput.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence t, int a,
                    int b, int c) {}
            @Override public void onTextChanged(CharSequence t, int a,
                    int b, int c) {
                refreshComposerAction();
                // Debounce: writing prefs on every keystroke is disk
                // churn while typing fast.
                if (draftSaveTask != null) {
                    uiHandler.removeCallbacks(draftSaveTask);
                }
                final String draftText = t.toString();
                draftSaveTask = () -> Store.saveDraft(
                        MainActivity.this, draftText);
                uiHandler.postDelayed(draftSaveTask, 450);
            }
            @Override public void afterTextChanged(Editable t) {}
        });
        chatInput.setOnKeyListener((v, keyCode, event) -> {
            // Hardware keyboard: Ctrl/Cmd+Enter sends, plain Enter
            // still inserts a newline in the multiline composer.
            if (event.getAction() == android.view.KeyEvent.ACTION_DOWN
                    && keyCode == android.view.KeyEvent.KEYCODE_ENTER
                    && (event.isCtrlPressed() || event.isMetaPressed())) {
                if (!sending) sendMessage();
                return true;
            }
            return false;
        });
        chatInput.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_SEND && !sending) {
                sendMessage();
                return true;
            }
            return false;
        });
        bar.addView(send, new LinearLayout.LayoutParams(dp(52), dp(52)));
        refreshComposerAction();
        root.addView(bar);
        root.addView(bottomNav("chat"), match());

        setContentView(root);
        animateScreen(root);
        updateConnectionSubtitle();
        long savedConversation = Store.conversationId(this);
        if (savedConversation > 0) {
            loadConversationMessages(savedConversation);
        } else {
            LinearLayout dayRow = row(Gravity.CENTER);
            dayRow.addView(pill("النهارده · محادثة جديدة", MUTED, SURFACE));
            messages.addView(dayRow, match());
            addBubble("أهلًا " + Store.name(this) + "! أنا X AI. "
                    + "اسألني أي حاجة، أو اختار بداية سريعة:", false);
            addSuggestionChips();
        }
        if (sending && !pendingUserText.isEmpty()) {
            // Returned/rebuilt mid-reply: the question is not in the
            // cached history yet, so put it back above the reply.
            addBubble(pendingUserText, true);
        }
        int pendingCount = OfflineCache.pendingCount(this);
        if (pendingCount > 0 && !sending) {
            setTyping("⏳ عندك " + pendingCount
                    + " رسالة محفوظة، هتتبعت لما النت يرجع. دوس هنا للمحاولة دلوقتي.");
        }
        flushPending();
        prewarmVoiceCache();
    }

    /** Blue circle morph: ≋ live when empty, ↑ send with text/attachment. */
    private void refreshComposerAction() {
        if (composerSend == null) return;
        boolean hasContent = attachmentUri != null || (chatInput != null
                && chatInput.getText().toString().trim().length() > 0);
        String glyph = sending ? "■" : hasContent ? "↑" : "≋";
        if (!glyph.equals(composerSend.getText().toString())) {
            composerSend.setText(glyph);
            composerSend.setContentDescription(sending ? "وقف الرد"
                    : hasContent ? "ابعت" : "محادثة لايف");
            if (reducedMotion) return;
            composerSend.animate().scaleX(1.14f).scaleY(1.14f)
                    .setDuration(110)
                    .withEndAction(() -> composerSend.animate()
                            .scaleX(1f).scaleY(1f).setDuration(140).start())
                    .start();
        }
    }


    /** Horizontal tools row above the composer: every chip is a real
     *  action or a real mode that changes the next request. */
    private View toolsChipsRow() {
        LinearLayout row = row(Gravity.CENTER_VERTICAL);
        row.setPadding(sidePadding(10), dp(2), sidePadding(10), dp(2));
        deepChip = toolChip(deepThinking ? "🧠 تفكير أعمق ✓" : "🧠 تفكير أعمق",
                () -> {
                    deepThinking = !deepThinking;
                    refreshToolChips();
                    toast(deepThinking ? "التفكير الأعمق شغال للرسالة الجاية"
                            : "التفكير الأعمق وقف");
                });
        row.addView(deepChip);
        webChip = toolChip(webSearchMode ? "🌐 بحث ويب ✓" : "🌐 بحث ويب",
                () -> {
                    webSearchMode = !webSearchMode;
                    refreshToolChips();
                    toast(webSearchMode
                            ? "بحث الويب شغال: الرد هييجي بمصادر"
                            : "بحث الويب وقف");
                });
        row.addView(webChip);
        row.addView(toolChip("📎 رفع وتحليل", () -> pickAttachment()));
        row.addView(toolChip("📷 كاميرا", this::capturePhoto));
        row.addView(toolChip("🎙 لايف", this::showVoice));
        row.addView(toolChip("🤖 الوكيل", this::showAgentPanel));
        row.addView(toolChip("🖼 صورة", () -> {
            if (chatInput != null) {
                chatInput.setText("اعمل لي صورة: ");
                chatInput.setSelection(chatInput.getText().length());
                chatInput.requestFocus();
            }
        }));
        row.addView(toolChip("◐ " + themeLabel(), this::cycleTheme));
        android.widget.HorizontalScrollView scroll =
                new android.widget.HorizontalScrollView(this);
        scroll.setHorizontalScrollBarEnabled(false);
        scroll.addView(row);
        refreshToolChips();
        return scroll;
    }

    private Button toolChip(String label, Runnable action) {
        Button chip = secondaryButton(label);
        chip.setTextSize(13);
        chip.setMinHeight(dp(48));
        chip.setPadding(dp(14), dp(8), dp(14), dp(8));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        params.setMargins(dp(3), dp(2), dp(3), dp(2));
        chip.setLayoutParams(params);
        chip.setOnClickListener(v -> action.run());
        return chip;
    }

    private void refreshToolChips() {
        if (deepChip != null) {
            deepChip.setText(deepThinking ? "🧠 تفكير أعمق ✓" : "🧠 تفكير أعمق");
            styleSegment(deepChip, deepThinking);
        }
        if (webChip != null) {
            webChip.setText(webSearchMode ? "🌐 بحث ويب ✓" : "🌐 بحث ويب");
            styleSegment(webChip, webSearchMode);
        }
    }

    private boolean chatNearBottom() {
        if (chatScroll == null) return true;
        View child = chatScroll.getChildAt(0);
        if (child == null) return true;
        int remaining = child.getHeight()
                - (chatScroll.getScrollY() + chatScroll.getHeight());
        return remaining < dp(320);
    }

    private void scrollChatToBottom(boolean smooth) {
        if (chatScroll == null) return;
        chatScroll.post(() -> {
            if (smooth && !reducedMotion) {
                chatScroll.smoothScrollTo(0,
                        Integer.MAX_VALUE / 2);
            } else {
                chatScroll.fullScroll(View.FOCUS_DOWN);
            }
        });
    }

    /** Stop the current reply for real: cancel the stream socket so
     *  the server stops generating, keep any partial text on screen. */
    private void stopSending() {
        if (!sending) return;
        chatGeneration++;
        sending = false;
        pendingUserText = "";
        Api.StreamHandle handle = activeStream;
        activeStream = null;
        if (handle != null) handle.cancel();
        setTyping("");
        refreshComposerAction();
        updateConnectionSubtitle();
        toast("وقفنا الرد. اللي وصل لحد دلوقتي محفوظ قدامك.");
    }

    /** Switching/new conversation mid-reply would paint the reply
     *  into the wrong conversation and steal its id back. Block the
     *  switch honestly; stopping the reply is one tap away. */
    private boolean canSwitchConversation() {
        if (!sending) return true;
        toast("استنى الرد الحالي يخلص أو وقّفه الأول، وبعدين بدّل المحادثة.");
        return false;
    }

    /** Side drawer: images/library/customize/projects/control/explore,
        conversations, and a blue new-chat button. */
    private void showDrawer() {
        enterScreen("drawer");
        voiceMode = false;
        LinearLayout root = column();
        root.setBackgroundColor(BG2);
        root.setPadding(sidePadding(18), dp(20), sidePadding(18), dp(18));
        LinearLayout head = row(Gravity.CENTER_VERTICAL);
        TextView title = text("X AI", 26, WHITE, true);
        heading(title);
        head.addView(title, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button close = iconButton("✕", "اقفل القائمة");
        close.setOnClickListener(v -> showChat());
        head.addView(close, new LinearLayout.LayoutParams(dp(48), dp(48)));
        root.addView(head, match());
        Button fresh = primaryButton("＋  محادثة جديدة");
        fresh.setOnClickListener(v -> {
            if (!canSwitchConversation()) return;
            Store.setConversationId(this, 0);
            showChat();
        });
        root.addView(fresh, match());
        String[][] items = {
                {"🖼", "صور", "اعمل لي صورة حلوة"},
                {"📚", "مكتبة", "افتح مكتبة ملفاتي ومشاريعي"},
                {"🎨", "تخصيص", ""},
                {"📁", "مشاريع", "وريني مشاريعي"},
                {"📱", "تحكم", ""},
                {"🧭", "استكشاف", "اقترح عليّ أفكار جديدة النهارده"},
                {"💬", "المحادثات", ""},
        };
        for (String[] item : items) {
            Button rowButton = secondaryButton(item[0] + "   " + item[1]);
            rowButton.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
            rowButton.setOnClickListener(v -> {
                if ("المحادثات".equals(item[1])) showConversations();
                else if ("تخصيص".equals(item[1])
                        || "تحكم".equals(item[1])) showSettings();
                else {
                    if (!canSwitchConversation()) return;
                    Store.setConversationId(this, 0);
                    showChat();
                    sendChatMessage(item[2], false);
                }
            });
            root.addView(rowButton, match());
        }
        // Live / keys / wake-word shortcuts with their real state.
        Button agentRow = secondaryButton("🤖  الوكيل والمهام والموافقات");
        agentRow.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        agentRow.setOnClickListener(v -> showAgentPanel());
        root.addView(agentRow, match());
        if (Store.paired(this)) {
            boolean stoppedNow = Store.stopped(this);
            Button stopRow = stoppedNow
                    ? secondaryButton("▶  التحكم في التليفون موقوف — شغّله")
                    : dangerButton("⛔  إيقاف فوري لتحكم التليفون");
            stopRow.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
            stopRow.setOnClickListener(v ->
                    setPhoneControlStopped(!Store.stopped(this),
                            this::showDrawer));
            root.addView(stopRow, match());
        }
        Button liveRow = primaryButton("🎙  لايف — كلمني بصوت مصري");
        liveRow.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        liveRow.setOnClickListener(v -> showVoice());
        root.addView(liveRow, match());
        Button keysRow = secondaryButton("🔑  المفاتيح والإعدادات");
        keysRow.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        keysRow.setOnClickListener(v -> showSettings());
        root.addView(keysRow, match());
        boolean wakeOn = Store.wakeWordEnabled(this);
        Button wakeRow = secondaryButton(wakeOn
                ? "🗣  كلمة التنبيه «إكس ايه آي» — شغالة ●"
                : "🗣  كلمة التنبيه «إكس ايه آي» — مقفولة ○");
        wakeRow.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        wakeRow.setOnClickListener(v -> showSettings());
        root.addView(wakeRow, match());
        if (Store.isAdminOrOwner(this)) {
            Button ownerRow = secondaryButton("👑  لوحة المالك");
            ownerRow.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
            ownerRow.setOnClickListener(v -> showOwnerPanel());
            root.addView(ownerRow, match());
        }
        Button themeRow = secondaryButton("◐  المظهر: " + themeLabel()
                + " — دوس للتبديل");
        themeRow.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        themeRow.setOnClickListener(v -> cycleTheme());
        root.addView(themeRow, match());
        JSONArray recent = OfflineCache.conversations(this);
        if (recent != null && recent.length() > 0) {
            root.addView(text("محادثات حديثة", 15, MUTED, true), match());
            for (int i = 0; i < Math.min(6, recent.length()); i++) {
                JSONObject row = recent.optJSONObject(i);
                if (row == null) continue;
                long cid = row.optLong("id", 0);
                String convTitle = row.optString("title", "محادثة");
                Button conv = secondaryButton("💬  " + convTitle);
                conv.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
                conv.setOnClickListener(v -> {
                    if (!canSwitchConversation()) return;
                    Store.setConversationId(this, cid);
                    showChat();
                });
                root.addView(conv, match());
            }
            Button all = secondaryButton("كل المحادثات ←");
            all.setOnClickListener(v -> showConversations());
            root.addView(all, match());
        }
        root.addView(text("YE · صاحب المشروع يوسف", 12, FAINT, true), match());
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
        // Drawer slides in from the start edge, then rows stagger
        // (never for reduced-motion / battery-saver users).
        if (!reducedMotion) {
            root.setTranslationX(dp(56));
            root.setAlpha(0f);
            root.animate().translationX(0f).alpha(1f).setDuration(300)
                    .setInterpolator(new DecelerateInterpolator()).start();
        }
        stagger(root);
    }

    /** + menu: camera/photos/files/add-ons/deeper thinking/live. */
    private void showPlusMenu() {
        String[] options = {"📷  كاميرا", "🖼  صور", "📎  رفع ملف وتحليله",
                "🎙  محادثة لايف",
                webSearchMode ? "🌐  بحث ويب ✓ شغال" : "🌐  بحث ويب بمصادر",
                deepThinking ? "🧠  تفكير أعمق ✓ شغال" : "🧠  تفكير أعمق",
                "🤖  الوكيل والمهام",
                "◐  المظهر: " + themeLabel(),
                "🧩  إعدادات وأدوات"};
        new AlertDialog.Builder(this)
                .setTitle("ضيف أو فعّل")
                .setItems(options, (dialog, which) -> {
                    switch (which) {
                        case 0: capturePhoto(); break;
                        case 1: pickAttachment("image/*"); break;
                        case 2: pickAttachment("*/*"); break;
                        case 3: showVoice(); break;
                        case 4:
                            webSearchMode = !webSearchMode;
                            refreshToolChips();
                            toast(webSearchMode
                                    ? "بحث الويب شغال: الرد هييجي بمصادر"
                                    : "بحث الويب وقف");
                            break;
                        case 5:
                            deepThinking = !deepThinking;
                            refreshToolChips();
                            toast(deepThinking
                                    ? "التفكير الأعمق شغال"
                                    : "التفكير الأعمق وقف");
                            break;
                        case 6: showAgentPanel(); break;
                        case 7: cycleTheme(); break;
                        default: showSettings(); break;
                    }
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    // ------------------------------------------- saved conversations (auto)
    private String conversationQuery = "";

    /** Friendly date for server timestamps (ISO or epoch-ish text). */
    private String friendlyWhen(String raw) {
        if (raw == null || raw.trim().isEmpty()) return "محادثة محفوظة";
        String value = raw.trim();
        // 2026-12-28T21:17:11 / 2026-12-28 21:17:11 -> 28/12 · 21:17
        java.util.regex.Matcher m = Pattern.compile(
                "(\\d{4})-(\\d{2})-(\\d{2})[T ](\\d{2}):(\\d{2})")
                .matcher(value);
        if (m.find()) {
            return m.group(3) + "/" + m.group(2)
                    + " · " + m.group(4) + ":" + m.group(5);
        }
        return value.length() > 28 ? value.substring(0, 28) : value;
    }

    private void showConversations() {
        enterScreen("conversations");
        final int generation = screenGeneration;
        voiceMode = false;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("المحادثات السابقة",
                "كل محادثة بتتحفظ تلقائيًا. ابحث أو دوس على أي واحدة "
                + "عشان تكمل من مكان ما وقفت.", "رجوع للشات",
                v -> showChat()));
        EditText search = input("🔎 ابحث في محادثاتك…",
                InputType.TYPE_CLASS_TEXT);
        search.setText(conversationQuery);
        search.setSelection(search.getText().length());
        search.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        root.addView(search, match());
        LinearLayout actions = row(Gravity.CENTER);
        Button fresh = primaryButton("＋ محادثة جديدة");
        fresh.setOnClickListener(v -> {
            if (!canSwitchConversation()) return;
            Store.setConversationId(this, 0);
            showChat();
        });
        actions.addView(fresh, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        actions.addView(spacer(dp(8)));
        Button refresh = secondaryButton("↻ تحديث");
        refresh.setOnClickListener(v -> showConversations());
        actions.addView(refresh, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        root.addView(actions, match());
        LinearLayout list = column();
        root.addView(list, match());
        root.addView(bottomNav("conversations"), match());
        list.addView(stateCard("⏳", "بجيب محادثاتك…",
                "لحظة واحدة وبنرتبهم من الأحدث."));
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        // Latest rows (cache first, then server) so search filters
        // instantly on the phone with no extra network.
        final JSONArray[] latest = {OfflineCache.conversations(this)};
        final boolean[] fromCache = {true};
        if (latest[0] != null && latest[0].length() > 0) {
            renderConversationRows(list, latest[0], true);
        }
        search.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence t, int a,
                    int b, int c) {}
            @Override public void onTextChanged(CharSequence t, int a,
                    int b, int c) {
                conversationQuery = t.toString().trim();
                // Debounce: rebuilding up to 60 rows on every
                // keystroke is the jank, filtering itself is cheap.
                if (conversationSearchTask != null) {
                    uiHandler.removeCallbacks(conversationSearchTask);
                }
                conversationSearchTask = () -> {
                    if (latest[0] != null
                            && "conversations".equals(currentScreen)) {
                        renderConversationRows(list, latest[0],
                                fromCache[0]);
                    }
                };
                uiHandler.postDelayed(conversationSearchTask, 180);
            }
            @Override public void afterTextChanged(Editable t) {}
        });
        final String convSession = Store.session(this);
        io(() -> {
            try {
                JSONArray rows = Api.getArray(server(), "/api/conversations",
                        "Bearer " + convSession);
                if (!sessionStill(convSession)) return;
                OfflineCache.saveConversations(this, rows);
                runOnUiThread(() -> {
                    if (generation != screenGeneration
                            || !"conversations".equals(currentScreen)) return;
                    latest[0] = rows;
                    fromCache[0] = false;
                    renderConversationRows(list, rows, false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration
                            || !"conversations".equals(currentScreen)) return;
                    if (latest[0] != null && latest[0].length() > 0) {
                        toast("مفيش نت — دي محادثاتك المحفوظة على التليفون.");
                        return;
                    }
                    list.removeAllViews();
                    list.addView(stateCard("⚠️", "معرفناش نجيب المحادثات",
                            e.getMessage()
                                    + "\nاتأكد من النت ودوس تحديث."));
                });
            }
        });
    }

    private void renderConversationRows(LinearLayout list, JSONArray rows,
                                        boolean fromCache) {
        renderConversationRows(list, rows, fromCache, 60);
    }

    private void renderConversationRows(LinearLayout list, JSONArray rows,
                                        boolean fromCache, int limit) {
        list.removeAllViews();
        String query = conversationQuery.toLowerCase(Locale.ROOT);
        java.util.List<JSONObject> matched = new ArrayList<>();
        for (int i = 0; i < rows.length(); i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row == null) continue;
            String title = row.optString("title", "محادثة");
            if (!query.isEmpty() && !title.toLowerCase(Locale.ROOT)
                    .contains(query)) continue;
            matched.add(row);
        }
        if (fromCache) {
            list.addView(stateCard("📴", "نسخة محفوظة على التليفون",
                    "بنحدّثها من السيرفر لو النت شغال."));
        }
        if (matched.isEmpty()) {
            list.addView(stateCard("💬",
                    query.isEmpty() ? "لسه مفيش محادثات محفوظة"
                            : "مفيش محادثة بالاسم ده",
                    query.isEmpty()
                            ? "ابدأ محادثة جديدة وهتتحفظ لوحدها."
                            : "جرّب كلمة تانية من عنوان المحادثة."));
            return;
        }
        long current = Store.conversationId(this);
        int shown = Math.min(limit, matched.size());
        for (int i = 0; i < shown; i++) {
            JSONObject row = matched.get(i);
            long id = row.optLong("id", 0);
            String title = row.optString("title", "محادثة");
            if (title.trim().isEmpty()) title = "محادثة";
            boolean isCurrent = id > 0 && id == current;
            LinearLayout item = listCard(isCurrent ? "●" : "💬",
                    (isCurrent ? "الحالية · " : "") + title,
                    friendlyWhen(row.optString("last_at", "")));
            String when = friendlyWhen(row.optString("last_at", ""));
            item.setContentDescription("محادثة " + title
                    + (isCurrent ? "، المحادثة الحالية" : "")
                    + (when.isEmpty() ? "" : "، " + when));
            item.setOnClickListener(v -> {
                if (!canSwitchConversation()) return;
                Store.setConversationId(this, id);
                showChat();
            });
            final String menuTitle = title;
            item.setOnLongClickListener(v -> {
                showConversationMenu(id, menuTitle, list, rows, fromCache);
                return true;
            });
            LinearLayout rowWrap = row(Gravity.CENTER_VERTICAL);
            rowWrap.addView(item, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            Button menu = iconButton("⋮", "خيارات المحادثة " + title);
            final String rowTitle = title;
            menu.setOnClickListener(v -> showConversationMenu(
                    id, rowTitle, list, rows, fromCache));
            rowWrap.addView(menu,
                    new LinearLayout.LayoutParams(dp(48), dp(48)));
            list.addView(rowWrap, match());
            if (i < 8 && query.isEmpty()) animateIn(item, i * 35L);
        }
        if (matched.size() > shown) {
            Button more = secondaryButton("عرض الباقي ("
                    + (matched.size() - shown) + " محادثة)");
            more.setOnClickListener(v -> renderConversationRows(
                    list, rows, fromCache, limit + 60));
            list.addView(more, match());
        }
    }

    private void showConversationMenu(long id, String title,
                                      LinearLayout list, JSONArray rows,
                                      boolean fromCache) {
        String[] options = {"💬 فتح المحادثة", "✏ إعادة تسمية",
                "🗑 حذف المحادثة"};
        new AlertDialog.Builder(this)
                .setTitle(title)
                .setItems(options, (dialog, which) -> {
                    if (which == 0) {
                        if (!canSwitchConversation()) return;
                        Store.setConversationId(this, id);
                        showChat();
                    } else if (which == 1) {
                        renameConversationDialog(id, title, list, rows,
                                fromCache);
                    } else {
                        // Deleting mid-reply would let the finishing
                        // stream resurrect the deleted conversation.
                        if (!canSwitchConversation()) return;
                        confirmAction("حذف المحادثة؟",
                                "«" + title + "» وكل رسايلها هيتمسحوا "
                                        + "من السيرفر ومن التليفون، "
                                        + "ومش هينفع ترجعها.",
                                "أيوه، احذف",
                                () -> deleteConversation(id, title));
                    }
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    private void renameConversationDialog(long id, String title,
                                          LinearLayout list,
                                          JSONArray rows,
                                          boolean fromCache) {
        EditText field = input("اسم المحادثة",
                InputType.TYPE_CLASS_TEXT);
        field.setText(title);
        field.setSelection(field.getText().length());
        new AlertDialog.Builder(this)
                .setTitle("إعادة تسمية المحادثة")
                .setView(field)
                .setPositiveButton("حفظ الاسم", (dialog, which) -> {
                    String next = field.getText().toString().trim();
                    if (next.isEmpty()) {
                        toast("اكتب اسم الأول");
                        return;
                    }
                    final String renameSession = Store.session(this);
                    io(() -> {
                        try {
                            if (!sessionStill(renameSession)) {
                                throw new IllegalStateException(
                                        "اتغير الحساب");
                            }
                            JSONObject reply = Api.patch(server(),
                                    "/api/conversations/" + id,
                                    new JSONObject().put("title", next),
                                    "Bearer " + renameSession);
                            String saved = reply.optString("title", next);
                            OfflineCache.renameConversation(this, id, saved);
                            runOnUiThread(() -> {
                                if (!sessionStill(renameSession)) return;
                                toast("اتغير اسم المحادثة ✓");
                                showConversations();
                            });
                        } catch (Exception e) {
                            runOnUiThread(() -> toast(
                                    "التسمية ما اتحفظتش: " + e.getMessage()));
                        }
                    });
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    private void deleteConversation(long id, String title) {
        final String deleteSession = Store.session(this);
        io(() -> {
            try {
                if (!sessionStill(deleteSession)) {
                    throw new IllegalStateException("اتغير الحساب");
                }
                Api.delete(server(), "/api/conversations/" + id,
                        "Bearer " + deleteSession);
                OfflineCache.deleteConversation(this, id);
                runOnUiThread(() -> {
                    if (!sessionStill(deleteSession)) return;
                    if (Store.conversationId(this) == id) {
                        Store.setConversationId(this, 0);
                    }
                    toast("اتحذفت المحادثة");
                    showConversations();
                });
            } catch (Exception e) {
                runOnUiThread(() -> toast(
                        "الحذف ما نفعش: " + e.getMessage()));
            }
        });
    }

    /** Render at most the newest 40 bubbles first (older on tap), so
     *  opening a long conversation stays fast and light on memory. */
    private void renderMessageRows(JSONArray rows) {
        if (messages == null) return;
        messages.removeAllViews();
        chatMsgs.clear();
        if (rows == null || rows.length() == 0) {
            addBubble("أهلًا " + Store.name(this) + "! كمّل من هنا.", false);
            return;
        }
        int from = Math.max(0, rows.length() - 40);
        if (from > 0) addOlderButton(rows, from);
        for (int i = from; i < rows.length(); i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row == null) continue;
            String content = row.optString("content", "");
            if (!content.isEmpty()) {
                addBubbleAt(content,
                        "user".equals(row.optString("role", "")), -1, false,
                        row.optString("provider", ""),
                        row.optString("model", ""));
            }
        }
        scrollChatToBottom(false);
    }

    /** "Older messages" button that re-arms for every older slice
     *  (the old two-level chain stranded everything past 120
     *  messages) and keeps the reading position while prepending. */
    private void addOlderButton(JSONArray rows, int from) {
        Button older = secondaryButton("↑ عرض رسائل أقدم ("
                + from + ")");
        older.setOnClickListener(v -> {
            int olderFrom = Math.max(0, from - 40);
            View child = chatScroll == null ? null
                    : chatScroll.getChildAt(0);
            int heightBefore = child == null ? 0 : child.getHeight();
            int scrollBefore = chatScroll == null ? 0
                    : chatScroll.getScrollY();
            messages.removeView(older);
            int insertAt = 0;
            for (int i = olderFrom; i < from; i++) {
                JSONObject row = rows.optJSONObject(i);
                if (row == null) continue;
                String content = row.optString("content", "");
                if (!content.isEmpty()) {
                    addBubbleAt(content,
                            "user".equals(row.optString("role", "")),
                            insertAt++, false,
                            row.optString("provider", ""),
                            row.optString("model", ""));
                }
            }
            if (olderFrom > 0) addOlderButton(rows, olderFrom);
            if (chatScroll != null && child != null) {
                // Prepending grows content above the viewport;
                // shift scroll by the same amount so the message
                // being read does not jump away.
                chatScroll.post(() -> chatScroll.scrollTo(0,
                        scrollBefore + Math.max(0,
                                child.getHeight() - heightBefore)));
            }
        });
        messages.addView(older, 0, match());
    }

    private void loadConversationMessages(long conversationId) {
        final int generation = screenGeneration;
        final String loadSession = Store.session(this);
        JSONArray cached = OfflineCache.messages(this, conversationId);
        final String cachedSignature =
                OfflineCache.messagesSignature(cached);
        if (cached != null && cached.length() > 0) {
            renderMessageRows(cached);
            if (!sending) {
                setTyping("دي نسخة محفوظة على التليفون، بنحدّثها…");
            }
        } else if (!sending) {
            setTyping("بفتح محادثتك المحفوظة…");
        }
        io(() -> {
            try {
                JSONArray rows = Api.getArray(server(),
                        "/api/conversations/" + conversationId,
                        "Bearer " + loadSession);
                if (!sessionStill(loadSession)) return;
                OfflineCache.saveMessages(this, conversationId, rows);
                runOnUiThread(() -> {
                    if (generation != screenGeneration
                            || !"chat".equals(currentScreen)
                            || Store.conversationId(this) != conversationId) {
                        return;
                    }
                    // Re-render only when content actually changed;
                    // an identical refresh must not rebuild bubbles
                    // or lose the user's scroll position. Never
                    // re-render mid-reply: it would wipe the turn
                    // the user just sent (history is already cached
                    // and shows on the next open).
                    if (!sending && !OfflineCache.messagesSignature(rows)
                            .equals(cachedSignature)) {
                        renderMessageRows(rows);
                    }
                    if (!sending) setTyping("");
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration
                            || !"chat".equals(currentScreen)) return;
                    if (sending) {
                        // The live turn owns the status/bubbles now.
                    } else if (cached != null && cached.length() > 0) {
                        setTyping("📴 مفيش نت — دي المحادثة المحفوظة على التليفون.");
                    } else {
                        setTyping("");
                        addBubble("معرفناش نفتح المحادثة المحفوظة: "
                                + e.getMessage(), false);
                    }
                });
            }
        });
    }

    private void sendMessage() {
        String message = chatInput.getText().toString().trim();
        if (message.isEmpty() && attachmentUri == null) return;
        if (sending) {
            toast("استنى الرد الحالي يخلص، أو دوس وقف الانتظار.");
            return;
        }
        chatInput.setText("");
        Store.saveDraft(this, "");
        String effective = message;
        if (webSearchMode && !effective.isEmpty()) {
            effective = "ابحث في الويب واديني إجابة بمصادر: " + effective;
        }
        if (deepThinking && !effective.isEmpty()) {
            effective = "فكّر بعمق خطوة خطوة قبل ما ترد: " + effective;
        }
        final String effectiveMessage = effective;
        if (attachmentUri == null) {
            sendChatMessage(effectiveMessage, false);
            return;
        }
        Uri uri = attachmentUri;
        String name = attachmentName;
        String type = attachmentType;
        long size = attachmentSize;
        final String uploadSession = Store.session(this);
        // Clear the composer slot without releasing the URI grant or
        // deleting a camera file yet: the IO copy below still needs
        // both. They are released in the finally block.
        attachmentUri = null;
        attachmentName = "";
        attachmentType = "";
        attachmentSize = 0;
        Store.clearAttachmentDraft(this);
        refreshAttachmentPreview();
        sending = true;
        // Generation token: «وقف الانتظار» during the upload bumps
        // chatGeneration; without this the upload finished anyway
        // and sent the message the user had just stopped.
        final int uploadGeneration = chatGeneration;
        pendingUserText = "📎 " + name
                + (message.isEmpty() ? "" : "\n" + message);
        addBubble(pendingUserText, true);
        refreshComposerAction();
        setTyping("برفع المرفق…");
        io(() -> {
            File copy = null;
            try {
                copy = prepareAttachmentForUpload(uri, name, type, size);
                String uploadType = copy.getName().endsWith(".jpg")
                        && type.startsWith("image/")
                        ? "image/jpeg"
                        : type.isEmpty() ? "application/octet-stream" : type;
                if (!sessionStill(uploadSession)) {
                    throw new IllegalStateException(
                            "اتغير الحساب أثناء الرفع، المرفق ما اتبعتش");
                }
                JSONObject uploaded = Api.uploadFile(server(),
                        "/api/files/upload", copy, uploadType,
                        "Bearer " + uploadSession,
                        (sent, total) -> {
                            int percent = total <= 0 ? 0
                                    : (int) Math.min(100,
                                            sent * 100 / total);
                            runOnUiThread(() -> {
                                if (uploadGeneration == chatGeneration) {
                                    setTyping("برفع المرفق… "
                                            + percent + "%");
                                }
                            });
                        });
                String note = uploaded.optString("message", "");
                String prompt = (effectiveMessage.isEmpty()
                        ? "حلّل المرفق ده وقولي عنه بالتفصيل."
                        : effectiveMessage)
                        + "\n\n[مرفق مرفوع: " + uploaded.optString("name", name)
                        + " | النوع: " + uploaded.optString("kind", "file")
                        + " | المسار: " + uploaded.optString("path", "")
                        + " | الحجم: " + uploaded.optLong("size", 0) + " بايت]"
                        + (note.isEmpty() ? "" : "\n" + note);
                runOnUiThread(() -> {
                    if (uploadGeneration != chatGeneration) {
                        // User stopped while uploading: do not send.
                        // Put the attachment back for a one-tap retry.
                        if (attachmentUri == null
                                && sessionStill(uploadSession)) {
                            attachmentUri = uri;
                            attachmentName = name;
                            attachmentType = type;
                            attachmentSize = size;
                            persistAttachmentDraft();
                            refreshAttachmentPreview();
                        }
                        return;
                    }
                    setTyping("");
                    sending = false;
                    if (!sessionStill(uploadSession)) {
                        pendingUserText = "";
                        return;
                    }
                    if (!note.isEmpty()) addBubble(note, false);
                    sendChatMessage(prompt, false, false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (uploadGeneration != chatGeneration) {
                        if (attachmentUri == null
                                && sessionStill(uploadSession)) {
                            attachmentUri = uri;
                            attachmentName = name;
                            attachmentType = type;
                            attachmentSize = size;
                            persistAttachmentDraft();
                            refreshAttachmentPreview();
                        }
                        return;
                    }
                    setTyping("");
                    sending = false;
                    pendingUserText = "";
                    refreshComposerAction();
                    // Keep the attachment ready so one tap resends it
                    // when the connection is back — unless the user
                    // already picked a new one, or switched account,
                    // in which case never overwrite/leak it.
                    if (attachmentUri == null
                            && sessionStill(uploadSession)) {
                        attachmentUri = uri;
                        attachmentName = name;
                        attachmentType = type;
                        attachmentSize = size;
                        persistAttachmentDraft();
                        refreshAttachmentPreview();
                    }
                    addBubble("معرفناش نرفع المرفق: " + e.getMessage()
                            + "\nالمرفق لسه جاهز تحت، دوس إرسال لما النت يرجع.",
                            false);
                });
            } finally {
                if (copy != null) copy.delete();
                // The copy is made; the original grant/camera file
                // are no longer needed unless the failure path above
                // restored the attachment for a one-tap resend.
                runOnUiThread(() -> {
                    if (!uri.equals(attachmentUri)) {
                        releaseAttachmentGrant(uri);
                        deleteCameraFileFor(uri);
                    }
                });
            }
        });
    }

    /** Release a persisted document grant. Android caps persisted
     *  grants per app; never releasing them eventually makes new
     *  attachment drafts die with the process. */
    private void releaseAttachmentGrant(Uri uri) {
        if (uri == null || !"content".equals(uri.getScheme())
                || CameraFileProvider.AUTHORITY.equals(uri.getAuthority())) {
            return;
        }
        try {
            getContentResolver().releasePersistableUriPermission(uri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION);
        } catch (Exception ignored) {}
    }

    private void deleteCameraFileFor(Uri uri) {
        if (uri == null
                || !CameraFileProvider.AUTHORITY.equals(uri.getAuthority())) {
            return;
        }
        String name = uri.getLastPathSegment();
        if (name == null || name.contains("/") || name.contains("..")) return;
        new File(new File(getCacheDir(), "camera"), name).delete();
    }

    /** Client-side mirror of the upload allowlist in Api. */
    private boolean isAllowedAttachment(String type, String name) {
        String mime = type == null ? "" : type.toLowerCase(Locale.US);
        if (mime.startsWith("image/") || mime.startsWith("video/")
                || mime.startsWith("audio/") || mime.startsWith("text/")) {
            return !"text/html".equals(mime);
        }
        switch (mime) {
            case "application/pdf":
            case "application/msword":
            case "application/vnd.ms-excel":
            case "application/vnd.ms-powerpoint":
            case "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            case "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            case "application/vnd.openxmlformats-officedocument.presentationml.presentation":
            case "application/zip":
            case "application/x-zip-compressed":
            case "application/json":
                return true;
            case "application/octet-stream":
            case "":
                String lower = name == null ? ""
                        : name.toLowerCase(Locale.US);
                return lower.matches(".*\\.(pdf|doc|docx|xls|xlsx|ppt|pptx|"
                        + "zip|txt|md|csv|json|jpg|jpeg|png|gif|webp|"
                        + "mp4|mov|mp3|m4a|wav|ogg)$");
            default:
                return false;
        }
    }

    private void pickAttachment() { pickAttachment("*/*"); }

    private void pickAttachment(String mime) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
        intent.setType(mime);
        if ("*/*".equals(mime)) {
            intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{
                    "image/*", "video/*", "audio/*", "application/pdf",
                    "text/*", "application/msword",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "application/vnd.ms-excel",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "application/zip"});
        }
        externalActivityExpected = true;
        try {
            startActivityForResult(intent, PICK_ATTACHMENT);
        } catch (Exception e) {
            externalActivityExpected = false;
            toast("مفيش تطبيق ملفات على التليفون يفتح الاختيار ده.");
        }
    }

    /** Real camera: system camera app writes a full photo into our
     *  cache through CameraFileProvider; no CAMERA permission needed. */
    private void capturePhoto() {
        Intent intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
        if (intent.resolveActivity(getPackageManager()) == null) {
            toast("مفيش تطبيق كاميرا على التليفون، اختار صورة من الصور.");
            pickAttachment("image/*");
            return;
        }
        try {
            File dir = new File(getCacheDir(), "camera");
            if (!dir.exists()) dir.mkdirs();
            cameraFile = new File(dir,
                    "photo-" + System.currentTimeMillis() + ".jpg");
            Uri output = CameraFileProvider.uriFor(cameraFile);
            intent.putExtra(MediaStore.EXTRA_OUTPUT, output);
            intent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    | Intent.FLAG_GRANT_READ_URI_PERMISSION);
            externalActivityExpected = true;
            startActivityForResult(intent, CAPTURE_PHOTO);
        } catch (Exception e) {
            externalActivityExpected = false;
            if (cameraFile != null) cameraFile.delete();
            toast("معرفناش نفتح الكاميرا: " + e.getMessage());
        }
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        externalActivityExpected = false;
        if (requestCode == CAPTURE_PHOTO) {
            if (resultCode != RESULT_OK || cameraFile == null
                    || !cameraFile.isFile() || cameraFile.length() == 0) {
                if (cameraFile != null) cameraFile.delete();
                cameraFile = null;
                if (resultCode == RESULT_OK) toast("الصورة ما اتسجلتش، جرب تاني.");
                return;
            }
            if (cameraFile.length() > MAX_ATTACHMENT_BYTES) {
                cameraFile.delete();
                cameraFile = null;
                toast("الصورة أكبر من 25MB، صوّر بجودة أقل أو اختار صورة أصغر.");
                return;
            }
            attachmentUri = CameraFileProvider.uriFor(cameraFile);
            attachmentType = "image/jpeg";
            attachmentName = cameraFile.getName();
            attachmentSize = cameraFile.length();
            persistAttachmentDraft();
            refreshAttachmentPreview();
            toast("اتصورت 📷 دوس إرسال عشان تبعتها.");
            return;
        }
        if (requestCode != PICK_ATTACHMENT || resultCode != RESULT_OK
                || data == null || data.getData() == null) return;
        try {
            getContentResolver().takePersistableUriPermission(data.getData(),
                    Intent.FLAG_GRANT_READ_URI_PERMISSION);
        } catch (Exception ignored) {}
        if (attachmentUri != null
                && !attachmentUri.equals(data.getData())) {
            releaseAttachmentGrant(attachmentUri);
            deleteCameraFileFor(attachmentUri);
        }
        attachmentUri = data.getData();
        attachmentType = getContentResolver().getType(attachmentUri);
        if (attachmentType == null) attachmentType = "";
        attachmentName = "مرفق";
        attachmentSize = 0;
        try (Cursor cursor = getContentResolver().query(attachmentUri,
                new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE},
                null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                String name = cursor.getString(0);
                if (name != null && !name.isEmpty()) attachmentName = name;
                if (!cursor.isNull(1)) attachmentSize = cursor.getLong(1);
            }
        } catch (Exception ignored) {}
        if (attachmentSize > MAX_ATTACHMENT_BYTES) {
            toast("الملف أكبر من 25MB، اختار ملف أصغر.");
            clearAttachment();
            return;
        }
        // Size 0 here can mean "provider did not report it"; the copy
        // step and Api both reject a truly empty/oversize file.
        if (!isAllowedAttachment(attachmentType, attachmentName)) {
            toast("نوع الملف ده مش مدعوم. اختار صورة أو فيديو أو صوت "
                    + "أو PDF أو مستند أو ZIP.");
            clearAttachment();
            return;
        }
        persistAttachmentDraft();
        refreshAttachmentPreview();
    }

    private void refreshAttachmentPreview() {
        refreshComposerAction();
        if (attachmentPreview == null) return;
        attachmentPreview.removeAllViews();
        if (attachmentUri == null) {
            attachmentPreview.setVisibility(View.GONE);
            return;
        }
        attachmentPreview.setVisibility(View.VISIBLE);
        attachmentPreview.setPadding(dp(10), dp(10), dp(10), dp(10));
        attachmentPreview.setBackgroundColor(Color.TRANSPARENT);
        attachmentPreview.setElevation(0);
        if (attachmentType.startsWith("image/")) {
            ImageView thumb = new ImageView(this);
            decorative(thumb);
            thumb.setScaleType(ImageView.ScaleType.CENTER_CROP);
            attachmentPreview.addView(thumb,
                    new LinearLayout.LayoutParams(dp(56), dp(56)));
            attachmentPreview.addView(spacer(dp(10)));
            // Decode off the UI thread: opening a cloud/document
            // provider stream and decoding on the main thread janks
            // or ANRs on a mid-range phone. Bounds first, sampled
            // near the 56dp target, EXIF rotation applied so camera
            // portraits are not sideways.
            final Uri thumbUri = attachmentUri;
            final int target = Math.max(1, dp(112));
            io(() -> {
                Bitmap bitmap = decodeSampled(thumbUri, target);
                if (bitmap == null) return;
                runOnUiThread(() -> {
                    if (thumbUri.equals(attachmentUri)) {
                        thumb.setImageBitmap(bitmap);
                    } else {
                        bitmap.recycle();
                    }
                });
            });
        }
        String icon = attachmentType.startsWith("video/") ? "🎬 "
                : attachmentType.startsWith("image/") ? "🖼 "
                : attachmentType.startsWith("audio/") ? "🎵 "
                : attachmentType.equals("application/pdf") ? "📕 " : "📎 ";
        String size = attachmentSize > 0
                ? " • " + formatBytes(attachmentSize) : "";
        LinearLayout labels = column();
        TextView label = text(icon + attachmentName, 15, WHITE, true);
        label.setSingleLine(true);
        label.setEllipsize(android.text.TextUtils.TruncateAt.END);
        label.setPadding(0, 0, 0, 0);
        labels.addView(label);
        TextView sub = text("جاهز للإرسال" + size + " · دوس ✕ للإلغاء", 12, GREEN, false);
        sub.setPadding(0, 0, 0, 0);
        labels.addView(sub);
        attachmentPreview.addView(labels, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button remove = roundButton("✕", WHITE, CARD2, 16);
        remove.setContentDescription("شيل المرفق");
        remove.setOnClickListener(v -> clearAttachment());
        attachmentPreview.addView(remove,
                new LinearLayout.LayoutParams(dp(48), dp(48)));
        animateIn(attachmentPreview, 0);
    }

    /** Sampled decode (longest side near targetPx) with EXIF
     *  rotation, or null. Runs on IO threads only. */
    private Bitmap decodeSampled(Uri uri, int targetPx) {
        try {
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            try (InputStream in = getContentResolver()
                    .openInputStream(uri)) {
                BitmapFactory.decodeStream(in, null, bounds);
            }
            if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null;
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inSampleSize = 1;
            while (Math.max(bounds.outWidth, bounds.outHeight)
                    / (options.inSampleSize * 2) >= targetPx) {
                options.inSampleSize *= 2;
            }
            Bitmap bitmap;
            try (InputStream in = getContentResolver()
                    .openInputStream(uri)) {
                bitmap = BitmapFactory.decodeStream(in, null, options);
            }
            return bitmap == null ? null : applyExifRotation(uri, bitmap);
        } catch (Exception e) {
            return null;
        }
    }

    private Bitmap applyExifRotation(Uri uri, Bitmap bitmap) {
        try (InputStream in = getContentResolver().openInputStream(uri)) {
            if (in == null) return bitmap;
            int orientation = new ExifInterface(in).getAttributeInt(
                    ExifInterface.TAG_ORIENTATION,
                    ExifInterface.ORIENTATION_NORMAL);
            Matrix matrix = new Matrix();
            switch (orientation) {
                case ExifInterface.ORIENTATION_ROTATE_90:
                    matrix.postRotate(90); break;
                case ExifInterface.ORIENTATION_ROTATE_180:
                    matrix.postRotate(180); break;
                case ExifInterface.ORIENTATION_ROTATE_270:
                    matrix.postRotate(270); break;
                case ExifInterface.ORIENTATION_FLIP_HORIZONTAL:
                    matrix.postScale(-1, 1); break;
                case ExifInterface.ORIENTATION_FLIP_VERTICAL:
                    matrix.postScale(1, -1); break;
                default:
                    return bitmap;
            }
            Bitmap rotated = Bitmap.createBitmap(bitmap, 0, 0,
                    bitmap.getWidth(), bitmap.getHeight(), matrix, true);
            if (rotated != bitmap) bitmap.recycle();
            return rotated;
        } catch (Exception e) {
            return bitmap;
        }
    }

    private void clearAttachment() {
        releaseAttachmentGrant(attachmentUri);
        deleteCameraFileFor(attachmentUri);
        attachmentUri = null;
        attachmentName = "";
        attachmentType = "";
        attachmentSize = 0;
        Store.clearAttachmentDraft(this);
        refreshAttachmentPreview();
    }

    private String formatBytes(long bytes) {
        if (bytes <= 0) return "";
        if (bytes < 1024) return bytes + " B";
        if (bytes < 1024 * 1024) {
            return String.format(Locale.US, "%.0f KB", bytes / 1024.0);
        }
        return String.format(Locale.US, "%.1f MB",
                bytes / 1024.0 / 1024.0);
    }

    /**
     * Weak-network upload prep: a huge camera photo is downscaled to
     * at most 2560px JPEG before upload (visually identical for chat,
     * a fraction of the bytes). Everything else uploads as-is.
     * Falls back to the original copy on any decode problem.
     */
    private File prepareAttachmentForUpload(Uri uri, String name,
                                            String type, long size)
            throws Exception {
        // JPEG only: PNG/WebP may carry transparency or sharp text
        // that a JPEG re-encode would damage.
        boolean shrinkable = "image/jpeg".equals(type);
        if (!shrinkable || (size > 0 && size <= 3L * 1024 * 1024)) {
            return copyAttachmentToCache(uri, name);
        }
        try {
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            try (InputStream in = getContentResolver()
                    .openInputStream(uri)) {
                BitmapFactory.decodeStream(in, null, bounds);
            }
            int longest = Math.max(bounds.outWidth, bounds.outHeight);
            if (longest <= 2560) return copyAttachmentToCache(uri, name);
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inSampleSize = 1;
            // Decode to at most ~3840px on the long side: sampling
            // only to >=2560 can still allocate a 5000px bitmap
            // (~75MB) from a 50MP Realme shot.
            while (longest / (options.inSampleSize * 2) >= 1920) {
                options.inSampleSize *= 2;
            }
            Bitmap bitmap;
            try (InputStream in = getContentResolver()
                    .openInputStream(uri)) {
                bitmap = BitmapFactory.decodeStream(in, null, options);
            }
            if (bitmap == null) return copyAttachmentToCache(uri, name);
            bitmap = applyExifRotation(uri, bitmap);
            float scale = 2560f / Math.max(bitmap.getWidth(),
                    bitmap.getHeight());
            Bitmap scaled = scale < 1f
                    ? Bitmap.createScaledBitmap(bitmap,
                            Math.max(1, Math.round(bitmap.getWidth() * scale)),
                            Math.max(1, Math.round(bitmap.getHeight() * scale)),
                            true)
                    : bitmap;
            File out = new File(getCacheDir(), "upload-"
                    + System.currentTimeMillis() + "-photo.jpg");
            try (FileOutputStream stream = new FileOutputStream(out)) {
                if (!scaled.compress(Bitmap.CompressFormat.JPEG, 84,
                        stream)) {
                    out.delete();
                    return copyAttachmentToCache(uri, name);
                }
            } finally {
                if (scaled != bitmap) scaled.recycle();
                bitmap.recycle();
            }
            if (out.length() <= 0
                    || (size > 0 && out.length() >= size)) {
                out.delete();
                return copyAttachmentToCache(uri, name);
            }
            return out;
        } catch (Exception e) {
            return copyAttachmentToCache(uri, name);
        }
    }

    private File copyAttachmentToCache(Uri uri, String name) throws Exception {
        String safe = name.replaceAll("[^A-Za-z0-9._-]+", "_");
        if (safe.isEmpty()) safe = "attachment";
        if (safe.length() > 80) safe = safe.substring(safe.length() - 80);
        File copy = new File(getCacheDir(),
                "upload-" + System.currentTimeMillis() + "-" + safe);
        long total = 0;
        try (InputStream in = getContentResolver().openInputStream(uri);
             FileOutputStream out = new FileOutputStream(copy)) {
            if (in == null) throw new IllegalStateException("معرفناش نفتح الملف");
            byte[] buffer = new byte[65536];
            int read;
            while ((read = in.read(buffer)) > 0) {
                total += read;
                if (total > MAX_ATTACHMENT_BYTES) {
                    copy.delete();
                    throw new IllegalStateException("الملف أكبر من 25MB");
                }
                out.write(buffer, 0, read);
            }
        }
        if (total <= 0) {
            copy.delete();
            throw new IllegalStateException("الملف فاضي");
        }
        return copy;
    }

    private void sendChatMessage(String message, boolean speakReply) {
        sendChatMessage(message, speakReply, true);
    }

    private void sendChatMessage(String message, boolean speakReply,
                                 boolean showUserBubble) {
        if (message.isEmpty() || sending) return;
        sending = true;
        refreshComposerAction();
        final int generation = ++chatGeneration;
        if (showUserBubble) pendingUserText = message;
        if (!voiceMode && showUserBubble) addBubble(message, true);
        if (needsPhoneControl(message) && !Store.paired(this)) {
            String warning = "عشان أنفذ ده على تليفونك محتاج إذن التحكم مرة واحدة. "
                    + "افتح الإعدادات واقرن التليفون وفعّل الإذن، وبعدها اطلب تاني.";
            if (voiceMode) {
                setVoiceStatus(warning);
                if (speakReply) speak(warning, false);
            } else {
                addBubble(warning, false);
                Button open = primaryButton("افتح الإعدادات");
                open.setOnClickListener(v -> showSettings());
                LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.WRAP_CONTENT,
                        LinearLayout.LayoutParams.WRAP_CONTENT);
                params.gravity = Gravity.END;
                params.setMargins(dp(4), dp(4), dp(4), dp(8));
                messages.addView(open, params);
                scrollChatToBottom(true);
            }
            sending = false;
            pendingUserText = "";
            refreshComposerAction();
            return;
        }
        final String chatSession = Store.session(this);
        final long chatCid = Store.conversationId(this);
        final long startedAt = System.currentTimeMillis();
        // Honest phases with elapsed time: thinking until the first
        // token, writing while tokens arrive. No fake reasoning text.
        final boolean[] firstToken = {false};
        Runnable ticker = new Runnable() {
            @Override public void run() {
                if (!sending || generation != chatGeneration) return;
                long seconds = (System.currentTimeMillis() - startedAt) / 1000;
                String phase = firstToken[0]
                        ? "✍ X AI بيكتب… " + seconds + "ث"
                        : "🧠 X AI بيفكر… " + seconds + "ث";
                if (voiceMode) setVoiceStatus(phase);
                else setTyping(phase + " · دوس ■ للإيقاف");
                uiHandler.postDelayed(this, 1000);
            }
        };
        ticker.run();
        if (needsToolRouting(message)) {
            sendChatViaTools(message, speakReply, generation,
                    chatSession, chatCid, firstToken);
        } else {
            sendChatStreaming(message, speakReply, generation,
                    chatSession, chatCid, firstToken, startedAt);
        }
    }

    /**
     * Requests that must execute tools (phone control, building
     * apps/games/projects, files, reminders, agent tasks, uploaded
     * attachment analysis) go through /api/chat, which owns tool
     * routing and approvals. Plain conversation streams token by
     * token from /api/chat/stream. The split is stated in the UI
     * phase text, never hidden.
     */
    private boolean needsToolRouting(String message) {
        String m = message.toLowerCase(Locale.ROOT);
        if (m.contains("[مرفق مرفوع:")) return true;
        if (needsPhoneControl(message)) return true;
        String[] hints = {"اعمل لعبة", "اعمل تطبيق", "اعمل مشروع",
                "اعمل موقع", "ابني", "ابنِ", "أنشئ ملف", "انشئ ملف",
                "zip", "فكرني", "ذكرني", "احفظ في الذاكرة",
                "شغّل الوكيل", "شغل الوكيل", "مهمة وكيل",
                "نفّذ", "نفذ الأمر", "حمّل", "نزّل ملف",
                "build an app", "build a game", "create a project"};
        for (String hint : hints) if (m.contains(hint)) return true;
        return false;
    }

    private void finishSending(int generation) {
        if (generation != chatGeneration) return;
        sending = false;
        pendingUserText = "";
        activeStream = null;
        setTyping("");
        refreshComposerAction();
        updateConnectionSubtitle();
    }

    private void sendChatStreaming(String message, boolean speakReply,
                                   int generation, String chatSession,
                                   long chatCid, boolean[] firstToken,
                                   long startedAt) {
        final ChatMsg[] streamMsg = {null};
        final StringBuilder streamed = new StringBuilder();
        final long[] streamCid = {chatCid};
        final String[] providerModel = {"", ""};
        final boolean[] sawStart = {false};
        final boolean[] sawEnd = {false};
        final String[] streamError = {""};
        final long[] lastPaintAt = {0};
        Api.StreamHandle handle = new Api.StreamHandle();
        activeStream = handle;
        io(() -> {
            try {
                if (!sessionStill(chatSession)) {
                    runOnUiThread(() -> finishSending(generation));
                    return;
                }
                JSONObject body = new JSONObject().put("message", message);
                if (chatCid > 0) body.put("conversation_id", chatCid);
                Api.streamChat(server(), "/api/chat/stream", body,
                        "Bearer " + chatSession, handle, (type, data) -> {
                    if ("start".equals(type)) {
                        sawStart[0] = true;
                        streamCid[0] = data.optLong("conversation_id",
                                chatCid);
                    } else if ("token".equals(type)) {
                        firstToken[0] = true;
                        String piece = data.optString("text", "");
                        if (data.optBoolean("replace", false)) {
                            streamed.setLength(0);
                        }
                        streamed.append(piece);
                        // Throttle paints to ~12/sec: token-by-token
                        // relayout is what janks a mid-range phone.
                        long now = System.currentTimeMillis();
                        if (now - lastPaintAt[0] < 80) return;
                        lastPaintAt[0] = now;
                        final String snapshot = streamed.toString();
                        runOnUiThread(() -> {
                            if (generation != chatGeneration
                                    || voiceMode
                                    || !"chat".equals(currentScreen)) {
                                return;
                            }
                            // After leaving/returning mid-stream the
                            // old bubble sits in a detached hierarchy;
                            // painting it would lose the reply.
                            if (streamMsg[0] == null
                                    || streamMsg[0].wrap == null
                                    || streamMsg[0].wrap.getParent()
                                            != messages) {
                                streamMsg[0] = addBubble(snapshot, false);
                            } else {
                                streamMsg[0].text = snapshot;
                                renderBubbleText(streamMsg[0]);
                            }
                            if (chatNearBottom()) scrollChatToBottom(false);
                        });
                    } else if ("end".equals(type)) {
                        sawEnd[0] = true;
                        providerModel[0] = data.optString("provider", "");
                        providerModel[1] = data.optString("model", "");
                        String notice = data.optString("notice", "");
                        if (!notice.isEmpty()) streamError[0] = notice;
                    } else if ("error".equals(type)
                            || "partial".equals(type)) {
                        streamError[0] = data.optString("message",
                                data.optString("reason", ""));
                        providerModel[0] = data.optString("provider",
                                providerModel[0]);
                    }
                });
                if (!sessionStill(chatSession)) {
                    runOnUiThread(() -> finishSending(generation));
                    return;
                }
                String answer = streamed.toString();
                long newCid = streamCid[0];
                if (newCid > 0) Store.setConversationId(this, newCid);
                OfflineCache.appendMessage(this, newCid, "user", message);
                if (!answer.isEmpty()) {
                    OfflineCache.appendMessage(this, newCid,
                            "assistant", answer);
                }
                runOnUiThread(() -> {
                    if (generation != chatGeneration) return;
                    long seconds = Math.max(1,
                            (System.currentTimeMillis() - startedAt) / 1000);
                    if (voiceMode) {
                        String shown = answer.isEmpty()
                                ? (streamError[0].isEmpty()
                                        ? "السيرفر ما ردش بنص."
                                        : streamError[0])
                                : answer;
                        setVoiceStatus(shown);
                        if (speakReply && !answer.isEmpty()) {
                            speak(shown, liveConversation);
                        }
                    } else if (!answer.isEmpty()
                            && "chat".equals(currentScreen)) {
                        boolean wasNearBottom = chatNearBottom();
                        if (streamMsg[0] == null
                                || streamMsg[0].wrap == null
                                || streamMsg[0].wrap.getParent()
                                        != messages) {
                            streamMsg[0] = addBubble(answer, false);
                        } else {
                            streamMsg[0].text = answer;
                            renderBubbleText(streamMsg[0]);
                        }
                        streamMsg[0].provider = providerModel[0];
                        streamMsg[0].model = providerModel[1];
                        refreshBubbleMeta(streamMsg[0]);
                        refreshMessageActions(streamMsg[0]);
                        if (!sawEnd[0] && !streamError[0].isEmpty()) {
                            addBubble("⚠ الرد وقف قبل ما يكمل: "
                                    + streamError[0], false);
                        } else if (!streamError[0].isEmpty()) {
                            addBubble(streamError[0], false);
                        }
                        setTyping("✓ خلص في " + seconds + "ث");
                        uiHandler.postDelayed(() -> {
                            if (generation == chatGeneration) setTyping("");
                        }, 2500);
                        // Do not yank a reader who scrolled up.
                        if (wasNearBottom) scrollChatToBottom(true);
                    } else if (!answer.isEmpty()) {
                        // Finished while on another screen: already
                        // cached above, shows when chat reopens.
                    } else {
                        addBubble(streamError[0].isEmpty()
                                ? "السيرفر ما ردش بنص. دوس ↻ إعادة توليد."
                                : streamError[0], false);
                    }
                    lastFailedMessage = "";
                    finishSending(generation);
                    if (!voiceMode && !answer.isEmpty()) {
                        setTyping("✓ خلص في " + seconds + "ث");
                        uiHandler.postDelayed(() -> {
                            if (generation == chatGeneration) setTyping("");
                        }, 2500);
                    }
                });
            } catch (Exception e) {
                if (handle.isCancelled()
                        || generation != chatGeneration) {
                    return;  // user stopped: partial stays on screen
                }
                // Offline before the stream even started: queue like
                // the classic path. Mid-stream failure keeps the
                // partial reply and offers regenerate instead.
                boolean offline = e instanceof IOException && !sawStart[0];
                boolean queued = offline && sessionStill(chatSession)
                        && OfflineCache.queuePending(this, message, chatCid);
                if (queued) {
                    OfflineCache.appendMessage(this, chatCid,
                            "user", message);
                }
                runOnUiThread(() -> {
                    if (generation != chatGeneration) return;
                    String partial = streamed.toString();
                    if (!partial.isEmpty() && !voiceMode
                            && "chat".equals(currentScreen)
                            && (streamMsg[0] == null
                                    || streamMsg[0].wrap == null
                                    || streamMsg[0].wrap.getParent()
                                            != messages)) {
                        streamMsg[0] = addBubble(partial, false);
                    }
                    String shown = queued
                            ? "📴 مفيش نت دلوقتي. رسالتك اتحفظت على التليفون "
                                    + "وهتتبعت لوحدها أول ما النت يرجع."
                            : (e.getMessage() == null
                                    ? "حصلت مشكلة، جرب تاني."
                                    : e.getMessage());
                    if (voiceMode) {
                        setVoiceStatus(shown);
                        if (speakReply && !queued) speak(shown, false);
                    } else {
                        addBubble(shown, false);
                        if (!queued && !(e instanceof Api.ApiException
                                && ((Api.ApiException) e)
                                        .isAuthFailure())) {
                            lastFailedMessage = message;
                            lastFailedSpeak = speakReply;
                        }
                        if (e instanceof Api.ApiException
                                && ((Api.ApiException) e)
                                        .isAuthFailure()) {
                            sessionChecked = false;
                            validateSessionOnce();
                        }
                    }
                    finishSending(generation);
                    if (queued) {
                        setTyping("⏳ رسالة محفوظة هتتبعت لما النت يرجع. "
                                + "دوس هنا للمحاولة دلوقتي.");
                    }
                });
            }
        });
    }

    private void sendChatViaTools(String message, boolean speakReply,
                                  int generation, String chatSession,
                                  long chatCid, boolean[] firstToken) {
        io(() -> {
            try {
                if (!sessionStill(chatSession)) {
                    runOnUiThread(() -> finishSending(generation));
                    return;
                }
                JSONObject body = new JSONObject().put("message", message);
                if (chatCid > 0) body.put("conversation_id", chatCid);
                JSONObject reply = Api.post(server(), "/api/chat", body,
                        "Bearer " + chatSession);
                if (!sessionStill(chatSession)) {
                    runOnUiThread(() -> finishSending(generation));
                    return;
                }
                firstToken[0] = true;
                long newCid = reply.optLong("conversation_id", chatCid);
                Store.setConversationId(this, newCid);
                String answer = reply.optString("answer", "");
                OfflineCache.appendMessage(this, newCid, "user", message);
                if (!answer.isEmpty()) {
                    OfflineCache.appendMessage(this, newCid,
                            "assistant", answer);
                }
                String notice = reply.optString("notice", "");
                String provider = reply.optString("provider", "");
                String model = reply.optString("model", "");
                runOnUiThread(() -> {
                    if (generation != chatGeneration) return;
                    String shown = answer.isEmpty()
                            ? "السيرفر ما ردش بنص." : answer;
                    if (voiceMode) {
                        setVoiceStatus(shown);
                        if (speakReply) speak(shown, liveConversation);
                    } else {
                        ChatMsg msg = addBubble(shown, false);
                        if (msg != null) {
                            msg.provider = provider;
                            msg.model = model;
                            refreshBubbleMeta(msg);
                        }
                        if (!notice.isEmpty()) addBubble(notice, false);
                    }
                    lastFailedMessage = "";
                    finishSending(generation);
                });
            } catch (Exception e) {
                boolean offline = e instanceof IOException;
                boolean queued = offline && sessionStill(chatSession)
                        && OfflineCache.queuePending(this, message, chatCid);
                if (queued) {
                    OfflineCache.appendMessage(this, chatCid,
                            "user", message);
                }
                runOnUiThread(() -> {
                    if (generation != chatGeneration) return;
                    String shown = queued
                            ? "📴 مفيش نت دلوقتي. رسالتك اتحفظت على التليفون "
                                    + "وهتتبعت لوحدها أول ما النت يرجع."
                            : (e.getMessage() == null
                                    ? "حصلت مشكلة، جرب تاني."
                                    : e.getMessage());
                    if (voiceMode) {
                        setVoiceStatus(shown);
                        if (speakReply && !queued) speak(shown, false);
                    } else {
                        addBubble(shown, false);
                        if (e instanceof Api.ApiException
                                && ((Api.ApiException) e)
                                        .isAuthFailure()) {
                            sessionChecked = false;
                            validateSessionOnce();
                        }
                    }
                    finishSending(generation);
                    if (queued) {
                        setTyping("⏳ رسالة محفوظة هتتبعت لما النت يرجع. "
                                + "دوس هنا للمحاولة دلوقتي.");
                    }
                });
            }
        });
    }

    /** Requests that act on the phone itself need pairing + permission. */
    private boolean needsPhoneControl(String message) {
        String m = message.toLowerCase(Locale.ROOT);
        String[] hints = {"افتح", "شغل", "شغّل", "ابعت", "أبعت", "واتساب", "تيك توك",
                "tiktok", "whatsapp", "efootball", "اي فوتبول", "على تليفوني",
                "في تليفوني", "تحكم في", "اقفل التطبيق", "دوس على"};
        for (String hint : hints) if (m.contains(hint)) return true;
        return false;
    }

    private ChatMsg addBubble(String value, boolean mine) {
        return addBubbleAt(value, mine, -1, true);
    }

    private ChatMsg addBubbleAt(String value, boolean mine, int index,
                                boolean animate) {
        return addBubbleAt(value, mine, index, animate, "", "");
    }

    /**
     * X AI chat bubble: the user's message sits in a rounded accent
     * bubble; X AI answers in open text with its X mark, rendered
     * Markdown/code, the real provider/model underneath, and an
     * action row (copy / copy code / listen / regenerate / edit).
     */
    private ChatMsg addBubbleAt(String value, boolean mine, int index,
                                boolean animate, String provider,
                                String model) {
        if (messages == null) return null;
        ChatMsg msg = new ChatMsg();
        msg.mine = mine;
        msg.text = value == null ? "" : value;
        msg.provider = provider == null ? "" : provider;
        msg.model = model == null ? "" : model;
        LinearLayout wrap = column();
        msg.wrap = wrap;
        boolean nearBottomBefore = chatNearBottom();
        if (!mine) {
            LinearLayout who = row(Gravity.CENTER_VERTICAL);
            // Decorative: the bubble itself is labelled «X AI: …».
            decorative(who);
            TextView mark = text("X", 12, Color.WHITE, true);
            mark.setGravity(Gravity.CENTER);
            mark.setPadding(0, 0, 0, 0);
            mark.setBackground(gradient(new int[]{GREEN, GREEN_DARK},
                    GradientDrawable.Orientation.TL_BR, dp(999), 0, 0));
            who.addView(mark, new LinearLayout.LayoutParams(dp(26), dp(26)));
            who.addView(spacer(dp(7)));
            TextView name = text("X AI", 12, MUTED, true);
            name.setPadding(0, dp(4), 0, dp(2));
            name.setLetterSpacing(0.08f);
            who.addView(name);
            decorative(mark);
            decorative(name);
            wrap.addView(who);
        }
        TextView bubble = text("", 16, mine ? Color.WHITE : WHITE, false);
        msg.body = bubble;
        renderBubbleText(msg);
        bubble.setLineSpacing(dp(3), 1.16f);
        int screenWidth = getResources().getDisplayMetrics().widthPixels;
        bubble.setMaxWidth(Math.min(
                (int) (screenWidth * (mine ? 0.82f : 0.94f)), dp(680)));
        if (mine) {
            bubble.setPadding(dp(15), dp(11), dp(15), dp(11));
            bubble.setBackground(gradient(
                    new int[]{GREEN_DARK, GREEN},
                    GradientDrawable.Orientation.TL_BR, dp(22), 0, 0));
            bubble.setElevation(dp(3));
        } else {
            bubble.setPadding(dp(4), dp(6), dp(4), dp(4));
            bubble.setBackgroundColor(Color.TRANSPARENT);
            bubble.setElevation(0);
        }
        bubble.setContentDescription((mine ? "رسالتك: " : "X AI: ")
                + msg.text);
        // Long-press actions must be reachable by keyboard/TalkBack
        // focus, not only by touch.
        bubble.setFocusable(true);
        bubble.setOnLongClickListener(v -> {
            showMessageActions(msg);
            return true;
        });
        wrap.addView(bubble);
        msg.meta = text("", 11, FAINT, false);
        msg.meta.setPadding(dp(4), dp(2), dp(4), 0);
        wrap.addView(msg.meta);
        refreshBubbleMeta(msg);
        // Only messages that can be among the newest four get an
        // action row built at all; older ones use long-press.
        // Building 4 buttons x 40 history bubbles is pure scroll
        // weight on a mid-range phone.
        boolean appending = index < 0
                || index >= messages.getChildCount();
        if (appending || index >= chatMsgs.size() - 3) {
            msg.actions = messageActionRow(msg);
            wrap.addView(msg.actions);
        }
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        // RTL: own messages hug the start edge, X AI the other side.
        params.gravity = mine ? Gravity.START : Gravity.END;
        params.setMargins(dp(4), dp(6), dp(4), dp(6));
        if (index < 0 || index >= messages.getChildCount()) {
            messages.addView(wrap, params);
            chatMsgs.add(msg);
        } else {
            messages.addView(wrap, index, params);
            chatMsgs.add(Math.min(index, chatMsgs.size()), msg);
        }
        // Only the newest few messages keep action rows at all;
        // older rows are removed from the hierarchy (rebuilt on
        // demand by refreshMessageActions), not just hidden.
        for (int i = 0; i < chatMsgs.size(); i++) {
            ChatMsg other = chatMsgs.get(i);
            if (other.actions != null && i < chatMsgs.size() - 4) {
                if (other.wrap != null) {
                    other.wrap.removeView(other.actions);
                }
                other.actions = null;
            }
        }
        if (animate) {
            animateIn(wrap, 0);
            // Own messages always scroll; incoming ones only when
            // the reader is already near the bottom.
            if (mine || nearBottomBefore) scrollChatToBottom(true);
        }
        return msg;
    }

    private void renderBubbleText(ChatMsg msg) {
        if (msg.body == null) return;
        if (msg.mine) {
            msg.body.setText(Markdown.render(msg.text, Color.WHITE,
                    Markdown.codeBackground(lightTheme),
                    lightTheme ? GREEN_DARK : LIME_LIGHT, this::openLink));
        } else {
            msg.body.setText(Markdown.render(msg.text, WHITE,
                    Markdown.codeBackground(lightTheme),
                    lightTheme ? GREEN_DARK : CYAN, this::openLink));
        }
        msg.body.setMovementMethod(LinkMovementMethod.getInstance());
        msg.body.setHighlightColor(Color.TRANSPARENT);
        // Streaming paints replace the text; the accessibility
        // label set at bubble creation would otherwise keep
        // reading the first partial snapshot forever.
        msg.body.setContentDescription(
                (msg.mine ? "رسالتك: " : "X AI: ") + msg.text);
    }

    private void refreshBubbleMeta(ChatMsg msg) {
        if (msg.meta == null) return;
        if (msg.mine) {
            msg.meta.setVisibility(View.GONE);
            return;
        }
        String label = "";
        if (!msg.model.isEmpty() || !msg.provider.isEmpty()) {
            label = "⚙ " + (msg.provider.isEmpty() ? "" : msg.provider)
                    + (msg.model.isEmpty() ? ""
                            : (msg.provider.isEmpty() ? "" : " · ")
                                    + msg.model);
        }
        msg.meta.setText(label);
        msg.meta.setVisibility(label.isEmpty() ? View.GONE : View.VISIBLE);
        if (!label.isEmpty()) rememberModel(label);
    }

    private void rememberModel(String label) {
        String clean = label.replace("⚙ ", "").trim();
        if (clean.isEmpty() || clean.equals(lastModelLabel)) return;
        lastModelLabel = clean;
        getSharedPreferences("xai_ui", MODE_PRIVATE).edit()
                .putString("last_model", clean).apply();
        updateConnectionSubtitle();
    }

    private LinearLayout messageActionRow(ChatMsg msg) {
        LinearLayout actions = row(Gravity.CENTER_VERTICAL);
        actions.setPadding(dp(2), dp(2), dp(2), dp(2));
        actions.addView(actionChip("📋 نسخ", () -> copyText(msg.text,
                "اتنسخت الرسالة")));
        if (Markdown.hasCodeBlock(msg.text)) {
            actions.addView(actionChip("‹› نسخ الكود", () -> copyText(
                    Markdown.firstCodeBlock(msg.text), "اتنسخ الكود")));
        }
        actions.addView(actionChip("🔊 اسمع", () -> {
            muted = false;
            speak(msg.text, false);
        }));
        if (msg.mine) {
            actions.addView(actionChip("✏ تعديل وإعادة إرسال",
                    () -> editAndResend(msg)));
        } else {
            actions.addView(actionChip("↻ إعادة توليد",
                    () -> regenerate(msg)));
        }
        return actions;
    }

    private Button actionChip(String label, Runnable action) {
        Button chip = secondaryButton(label);
        chip.setTextSize(12);
        chip.setMinHeight(dp(48));
        chip.setPadding(dp(10), dp(6), dp(10), dp(6));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        params.setMargins(dp(2), dp(1), dp(2), dp(1));
        chip.setLayoutParams(params);
        chip.setOnClickListener(v -> action.run());
        return chip;
    }

    private void refreshMessageActions(ChatMsg msg) {
        if (msg.wrap == null) return;
        int at = msg.actions == null ? -1
                : msg.wrap.indexOfChild(msg.actions);
        if (msg.actions != null) msg.wrap.removeView(msg.actions);
        msg.actions = messageActionRow(msg);
        msg.wrap.addView(msg.actions, at < 0 ? msg.wrap.getChildCount() : at);
    }

    private void copyText(String value, String toastText) {
        ClipboardManager clipboard = (ClipboardManager)
                getSystemService(Context.CLIPBOARD_SERVICE);
        if (clipboard != null && value != null && !value.isEmpty()) {
            clipboard.setPrimaryClip(ClipData.newPlainText("X AI", value));
            toast(toastText);
        }
    }

    private void showMessageActions(ChatMsg msg) {
        java.util.List<String> options = new ArrayList<>();
        options.add("📋 نسخ");
        if (Markdown.hasCodeBlock(msg.text)) options.add("‹› نسخ الكود");
        options.add("🔊 اسمعها");
        options.add(msg.mine ? "✏ تعديل وإعادة إرسال" : "↻ إعادة توليد");
        new AlertDialog.Builder(this)
                .setTitle(msg.mine ? "رسالتك" : "رسالة X AI")
                .setItems(options.toArray(new String[0]), (dialog, which) -> {
                    String chosen = options.get(which);
                    if (chosen.contains("نسخ الكود")) {
                        copyText(Markdown.firstCodeBlock(msg.text),
                                "اتنسخ الكود");
                    } else if (chosen.contains("نسخ")) {
                        copyText(msg.text, "اتنسخت الرسالة");
                    } else if (chosen.contains("اسمع")) {
                        muted = false;
                        speak(msg.text, false);
                    } else if (msg.mine) {
                        editAndResend(msg);
                    } else {
                        regenerate(msg);
                    }
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    /** Edit = load into the composer; sending posts it as a new turn
     *  in the same conversation (history is never silently rewritten). */
    private void editAndResend(ChatMsg msg) {
        if (sending) {
            toast("استنى الرد الحالي يخلص أو وقّفه الأول.");
            return;
        }
        if (!"chat".equals(currentScreen) || chatInput == null) showChat();
        if (chatInput == null) return;
        chatInput.setText(msg.text);
        chatInput.setSelection(chatInput.getText().length());
        chatInput.requestFocus();
        Store.saveDraft(this, msg.text);
        refreshComposerAction();
        scrollChatToBottom(true);
        toast("عدّل الرسالة ودوس إرسال — هتتبعت كرسالة جديدة في نفس المحادثة.");
    }

    /** Regenerate = ask again from the user turn before this reply. */
    private void regenerate(ChatMsg msg) {
        if (sending) {
            toast("استنى الرد الحالي يخلص أو وقّفه الأول.");
            return;
        }
        int at = chatMsgs.indexOf(msg);
        String prompt = "";
        for (int i = (at < 0 ? chatMsgs.size() : at) - 1; i >= 0; i--) {
            if (chatMsgs.get(i).mine) {
                prompt = chatMsgs.get(i).text;
                break;
            }
        }
        if (prompt.isEmpty()) {
            toast("مفيش رسالة قبل الرد ده نعيد توليدها.");
            return;
        }
        toast("بنعيد توليد الرد…");
        sendChatMessage(prompt, false, false);
    }

    private static final Pattern LINK_PATTERN = Pattern.compile(
            "(https?://[^\\s<>\"']+|www\\.[^\\s<>\"']+)",
            Pattern.CASE_INSENSITIVE);

    /** Make URLs in a message tappable. Download-looking links (apk,
     *  zip, pdf, media, /download/) go through DownloadManager into
     *  the Downloads folder with a progress notification; other links
     *  open in the browser. */
    private void linkify(TextView view, String value) {
        if (value == null) return;
        Matcher matcher = LINK_PATTERN.matcher(value);
        SpannableString spannable = null;
        while (matcher.find()) {
            String raw = matcher.group();
            String trimmed = raw.replaceAll("[).,،؛!?]+$", "");
            if (trimmed.isEmpty()) continue;
            if (spannable == null) spannable = new SpannableString(value);
            final String url = trimmed.toLowerCase(Locale.US).startsWith("www.")
                    ? "https://" + trimmed : trimmed;
            spannable.setSpan(new ClickableSpan() {
                @Override public void onClick(View widget) {
                    openLink(url);
                }
                @Override public void updateDrawState(TextPaint ds) {
                    ds.setColor(CYAN);
                    ds.setUnderlineText(true);
                }
            }, matcher.start(), matcher.start() + trimmed.length(),
                    Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        if (spannable != null) {
            view.setText(spannable);
            view.setMovementMethod(LinkMovementMethod.getInstance());
            view.setHighlightColor(Color.TRANSPARENT);
        }
    }

    private void openLink(String url) {
        String lower = url.toLowerCase(Locale.US);
        boolean download = lower.startsWith("https://")
                && (lower.contains("/download")
                || lower.matches(".*\\.(apk|zip|rar|7z|pdf|mp4|mp3|wav|png|jpg|jpeg|gif|webp|docx?|xlsx?|pptx?)(\\?.*)?$"));
        if (download) {
            try {
                String name = Uri.parse(url).getLastPathSegment();
                if (name != null) {
                    name = name.replaceAll("[^A-Za-z0-9._-]+", "_");
                }
                if (name == null || name.isEmpty() || !name.contains(".")
                        || name.startsWith(".")) {
                    name = "x-ai-download-" + System.currentTimeMillis();
                }
                if (name.length() > 100) {
                    name = name.substring(name.length() - 100);
                }
                DownloadManager manager = (DownloadManager)
                        getSystemService(Context.DOWNLOAD_SERVICE);
                DownloadManager.Request request =
                        new DownloadManager.Request(Uri.parse(url));
                request.setTitle(name);
                request.setDescription("بينزل من X AI");
                request.setNotificationVisibility(
                        DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                request.setDestinationInExternalPublicDir(
                        Environment.DIRECTORY_DOWNLOADS, name);
                manager.enqueue(request);
                toast("بدأ التنزيل ⬇ هتلاقيه في التنزيلات: " + name);
                return;
            } catch (Exception ignored) {
                // Fall through to the browser.
            }
        }
        try {
            externalActivityExpected = true;
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
        } catch (Exception e) {
            externalActivityExpected = false;
            toast("معرفناش نفتح الرابط ده.");
        }
    }

    /** Quick starters under the greeting; tapping one sends it. */
    private void addSuggestionChips() {
        String[][] starters = {
                {"🎓", "تعلّم: اشرح لي حاجة جديدة"},
                {"🖼", "صورة: اعمل لي صورة حلوة"},
                {"✍", "كتابة: اكتب لي نص قصير"},
                {"🎮", "لعبة: اعمل لي لعبة صغيرة"},
                {"🗂", "خطة: اعمل لي خطة لليوم"},
                {"🧠", "تفكير: فكّر معايا في فكرة"},
        };
        LinearLayout chips = column();
        for (int i = 0; i < starters.length; i += 2) {
            LinearLayout pair = row(Gravity.CENTER);
            for (int k = i; k < Math.min(i + 2, starters.length); k++) {
                String starter = starters[k][1];
                Button chip = secondaryButton(starters[k][0] + "  " + starter);
                chip.setTextSize(14);
                chip.setMinHeight(dp(58));
                chip.setGravity(Gravity.CENTER);
                chip.setOnClickListener(v -> {
                    messages.removeView(chips);
                    sendChatMessage(starter, false);
                });
                LinearLayout.LayoutParams chipParams = new LinearLayout.LayoutParams(0,
                        LinearLayout.LayoutParams.WRAP_CONTENT, 1);
                chipParams.setMargins(dp(4), dp(4), dp(4), dp(4));
                pair.addView(chip, chipParams);
            }
            chips.addView(pair, match());
        }
        Button live = primaryButton("🎙 كلمني لايف بصوت مصري");
        live.setOnClickListener(v -> showVoice());
        LinearLayout.LayoutParams liveParams = match();
        liveParams.setMargins(dp(4), dp(6), dp(4), dp(6));
        chips.addView(live, liveParams);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        params.setMargins(dp(2), dp(6), dp(2), dp(6));
        messages.addView(chips, params);
        stagger(chips);
    }

    // --------------------------------------------------------------- voice
    private void showVoice() { showVoice(true); }

    private void showVoice(boolean autoListen) {
        enterScreen("voice");
        WakeWordService.pause(this);
        voiceMode = true;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(sidePadding(22), dp(20), sidePadding(22), dp(22));

        LinearLayout head = row(Gravity.CENTER_VERTICAL);
        LinearLayout headText = column();
        TextView headTitle = text("X AI لايف", 29, WHITE, true);
        heading(headTitle);
        headTitle.setPadding(0, 0, 0, 0);
        headText.addView(headTitle);
        TextView headSub = text("صوت مصري من سيرفر X AI · من غير صوت جوجل",
                12, MUTED, false);
        headSub.setPadding(0, 0, 0, 0);
        headText.addView(headSub);
        head.addView(headText, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button endTop = iconButton("✕", "إنهاء اللايف");
        endTop.setOnClickListener(v -> endVoice());
        head.addView(endTop, new LinearLayout.LayoutParams(dp(48), dp(48)));
        root.addView(head, match());

        // Layered orb: soft halo, ring, gradient core. Tap it while
        // X AI is talking to interrupt and speak immediately.
        // Orb scales to the smaller screen side so controls stay
        // reachable in landscape / split-screen on the Realme.
        int orbWrapDp = Math.max(190, Math.min(280,
                (int) (Math.min(getResources().getDisplayMetrics().widthPixels,
                        getResources().getDisplayMetrics().heightPixels)
                        / getResources().getDisplayMetrics().density)
                        - 72));
        int orbDp = (int) (orbWrapDp * 0.79f);
        int ringDp = (int) (orbWrapDp * 0.89f);
        FrameLayout orbWrap = new FrameLayout(this);
        View halo = new View(this);
        decorative(halo);
        halo.setBackground(gradient(new int[]{GREEN_SOFT, BG},
                GradientDrawable.Orientation.TL_BR, dp(999), 0, 0));
        orbWrap.addView(halo, new FrameLayout.LayoutParams(dp(orbWrapDp), dp(orbWrapDp)));
        View ring = new View(this);
        decorative(ring);
        ring.setBackground(gradient(new int[]{Color.TRANSPARENT,
                Color.TRANSPARENT}, GradientDrawable.Orientation.TL_BR,
                dp(999), dp(1), BORDER));
        pulseView(ring, 1.05f, 2600);
        FrameLayout.LayoutParams ringParams =
                new FrameLayout.LayoutParams(dp(ringDp), dp(ringDp));
        ringParams.gravity = Gravity.CENTER;
        orbWrap.addView(ring, ringParams);
        voiceCircle = text("X.", Math.max(40, orbDp / 4), Color.WHITE, true);
        voiceCircle.setGravity(Gravity.CENTER);
        voiceCircle.setContentDescription("دوس عشان تقاطع وتتكلم");
        voiceCircle.setFocusable(true);
        voiceCircle.setBackground(orbBg(GREEN));
        voiceCircle.setElevation(dp(14));
        FrameLayout.LayoutParams orbParams =
                new FrameLayout.LayoutParams(dp(orbDp), dp(orbDp));
        orbParams.gravity = Gravity.CENTER;
        orbWrap.addView(voiceCircle, orbParams);
        LinearLayout.LayoutParams wrapParams =
                new LinearLayout.LayoutParams(dp(orbWrapDp), dp(orbWrapDp));
        wrapParams.setMargins(0, dp(22), 0, dp(10));
        root.addView(orbWrap, wrapParams);
        pulseVoiceCircle(1500);
        voiceCircle.setOnClickListener(v -> interruptAndListen());

        // Waveform bars under the orb, pulsing out of phase.
        LinearLayout wave = row(Gravity.CENTER);
        wave.setGravity(Gravity.CENTER);
        int[] barHeights = {14, 26, 38, 26, 14};
        for (int i = 0; i < barHeights.length; i++) {
            View barView = new View(this);
            decorative(barView);
            barView.setBackground(gradient(new int[]{LIME_LIGHT, GREEN_DARK},
                    GradientDrawable.Orientation.TOP_BOTTOM, dp(999), 0, 0));
            LinearLayout.LayoutParams barParams =
                    new LinearLayout.LayoutParams(dp(6), dp(barHeights[i]));
            barParams.setMargins(dp(4), dp(4), dp(4), dp(4));
            wave.addView(barView, barParams);
            final View pulseTarget = barView;
            final long delay = i * 130L;
            barView.postDelayed(() -> pulseView(pulseTarget, 1.35f, 620), delay);
        }
        root.addView(wave, match());

        LinearLayout stateRow = row(Gravity.CENTER);
        voiceState = pill("جاهز", GREEN, GREEN_SOFT);
        voiceState.setTextSize(15);
        stateRow.addView(voiceState);
        root.addView(stateRow, match());

        LinearLayout transcriptCard = card();
        voiceStatus = text("اتكلم على طول، أنا سامعك. "
                + "ولو بتكلم وعايز تقاطعني دوس على الدايرة.",
                16, WHITE, false);
        voiceStatus.setGravity(Gravity.CENTER);
        // Announcements de-duped in setVoiceStatus: the recording /
        // thinking ticker rewrites this every second.
        voiceStatus.setAccessibilityLiveRegion(
                View.ACCESSIBILITY_LIVE_REGION_NONE);
        transcriptCard.addView(voiceStatus, match());
        voiceTranscript = text("", 15, GREEN, true);
        voiceTranscript.setGravity(Gravity.CENTER);
        transcriptCard.addView(voiceTranscript, match());
        root.addView(transcriptCard, match());

        voiceTalkButton = primaryButton("🎙 اتكلم لايف");
        voiceTalkButton.setTextSize(18);
        voiceTalkButton.setOnClickListener(v -> {
            if (speaking) interruptAndListen();
            else if (listening) stopListening();
            else {
                liveConversation = true;
                ensureMicPermission("live");
            }
        });
        root.addView(voiceTalkButton, match());

        LinearLayout controls = row(Gravity.CENTER);
        voiceMuteButton = secondaryButton(muted ? "🔊 صوت الرد" : "🔇 اكتم الرد");
        voiceMuteButton.setOnClickListener(v -> {
            muted = !muted;
            if (muted) stopSpeech();
            voiceMuteButton.setText(muted ? "🔊 صوت الرد" : "🔇 اكتم الرد");
            setVoiceStatus(muted ? "صوت الرد مكتوم، الرد هيظهر مكتوب."
                    : "صوت الرد شغال بصوت X AI المصري.");
        });
        controls.addView(voiceMuteButton, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        controls.addView(spacer(dp(10)));
        voiceRecordButton = secondaryButton("⏺ سجل ريكورد");
        voiceRecordButton.setOnClickListener(v -> {
            if (recording) stopRecordingAndSend();
            else ensureMicPermission("record");
        });
        controls.addView(voiceRecordButton, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        root.addView(controls, match());

        Button end = secondaryButton("إنهاء والرجوع للشات");
        end.setOnClickListener(v -> endVoice());
        root.addView(end, match());
        root.addView(bottomNav("live"), match());
        updateVoiceButtons();
        if (!lastVoiceState.isEmpty() && voiceState != null) {
            voiceState.setText(lastVoiceState);
        }

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        stagger(root);
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            setVoiceStatus("التعرف على الصوت مش متاح على الجهاز ده. "
                    + "تقدر تسجل ريكورد وتبعته، وهنحاول نفرغه على السيرفر.");
            voiceTalkButton.setEnabled(false);
        } else if (autoListen) {
            // Opening live means start listening right away, after permission.
            liveConversation = true;
            ensureMicPermission("live");
        }
    }

    private void endVoice() {
        stopVoice();
        voiceMode = false;
        WakeWordService.resume(this);
        showChat();
    }

    /** Barge-in: stop the server voice (or a pending reply) now and
     *  listen immediately. Works while speaking AND while thinking. */
    private void interruptAndListen() {
        if (!voiceMode || listening || recording) return;
        if (voiceCircle != null) voiceCircle.performHapticFeedback(
                android.view.HapticFeedbackConstants.KEYBOARD_TAP);
        stopSpeech();
        if (sending) {
            chatGeneration++;  // discard the late reply
            sending = false;
            if (activeStream != null) {
                activeStream.cancel();
                activeStream = null;
            }
            refreshComposerAction();
        }
        liveConversation = true;
        setVoiceStatus("تمام، سامعك، اتكلم.");
        ensureMicPermission("live");
    }

    private GradientDrawable orbBg(int accent) {
        // 2040 orb: cyan heart, electric-blue body, deep edge.
        return gradient(new int[]{LIME_LIGHT, GREEN, GREEN_DARK},
                GradientDrawable.Orientation.TL_BR, dp(999), dp(2), accent);
    }

    private void pulseVoiceCircle(long durationMs) {
        if (voiceCircle == null || reducedMotion) return;
        voiceCircle.clearAnimation();
        ScaleAnimation pulse = new ScaleAnimation(
                1.0f, 1.07f, 1.0f, 1.07f,
                Animation.RELATIVE_TO_SELF, 0.5f,
                Animation.RELATIVE_TO_SELF, 0.5f);
        pulse.setDuration(durationMs);
        pulse.setRepeatCount(Animation.INFINITE);
        pulse.setRepeatMode(Animation.REVERSE);
        pulse.setInterpolator(new DecelerateInterpolator());
        voiceCircle.startAnimation(pulse);
    }

    private void setVoiceState(String state) {
        // The per-second tickers call this with the same state;
        // restarting the orb pulse every second made it stutter.
        if (state.equals(lastVoiceState) && voiceCircle != null
                && voiceState != null
                && state.equals(voiceState.getText().toString())) {
            return;
        }
        lastVoiceState = state;
        if (voiceCircle != null && !"بيسمع".equals(state)) {
            voiceCircle.setScaleX(1f);
            voiceCircle.setScaleY(1f);
        }
        // One blue family, four readable states: listening (bright,
        // voice-driven), thinking (deep, slow), speaking (blue,
        // steady pulse), error (red), ready (calm).
        boolean error = "خطأ".equals(state);
        boolean thinking = "بيفكر".equals(state);
        if (voiceState != null) {
            voiceState.setText(state);
            int fg = error ? DANGER : thinking ? LIME_LIGHT : GREEN;
            voiceState.setTextColor(fg);
            voiceState.setBackgroundColor(Color.TRANSPARENT);
        }
        if (voiceCircle != null) {
            voiceCircle.setBackground(orbBg(error ? DANGER : GREEN));
            voiceCircle.setTextColor(Color.WHITE);
            voiceCircle.setContentDescription("بيتكلم".equals(state)
                    || thinking
                    ? "دوس عشان تقاطع وتتكلم" : "دوس عشان تتكلم");
        }
        if ("بيسمع".equals(state)) {
            // RMS level drives the orb; no canned pulse fighting it.
            if (voiceCircle != null) voiceCircle.clearAnimation();
        } else if (thinking) pulseVoiceCircle(520);
        else if ("بيتكلم".equals(state)) pulseVoiceCircle(800);
        else if (error) {
            if (voiceCircle != null) shake(voiceCircle);
        } else pulseVoiceCircle(1500);
        updateVoiceButtons();
    }

    /** Wake-word outside the app needs notifications too: the
     *  persistent notification + stop action is the visible
     *  safeguard, so listening without it is never allowed. */
    private boolean wakeNotificationsGranted() {
        return Build.VERSION.SDK_INT < 33
                || checkSelfPermission(
                        Manifest.permission.POST_NOTIFICATIONS)
                        == PackageManager.PERMISSION_GRANTED;
    }

    private void ensureMicPermission(String action) {
        boolean micGranted = checkSelfPermission(
                Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED;
        if (micGranted && (!"wake".equals(action)
                || wakeNotificationsGranted())) {
            if ("record".equals(action)) startRecording();
            else if ("profile".equals(action)) startProfileRecording();
            else if ("wake".equals(action)) startWakeWord();
            else startListening();
            return;
        }
        pendingVoiceAction = action;
        externalActivityExpected = true;
        if ("wake".equals(action) && Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO,
                    Manifest.permission.POST_NOTIFICATIONS}, MIC_PERMISSION);
        } else {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},
                    MIC_PERMISSION);
        }
    }

    private void startWakeWord() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                        != PackageManager.PERMISSION_GRANTED
                || !wakeNotificationsGranted()) {
            Store.setWakeWordEnabled(this, false);
            toast("كلمة التنبيه محتاجة إذن المايك والإشعارات مع بعض، "
                    + "عشان الإشعار الثابت وزر الإيقاف يفضلوا ظاهرين.");
            return;
        }
        Store.setWakeWordEnabled(this, true);
        try {
            WakeWordService.start(this);
            toast("كلمة التنبيه شغالة: قول «إكس ايه آي» من أي مكان");
        } catch (Exception e) {
            Store.setWakeWordEnabled(this, false);
            toast("معرفناش نشغل كلمة التنبيه: " + e.getMessage());
        }
    }

    @Override public void onRequestPermissionsResult(int requestCode,
            String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        externalActivityExpected = false;
        if (requestCode != MIC_PERMISSION) return;
        // Match results by permission name: the wake request asks
        // for microphone + notifications together.
        boolean granted = checkSelfPermission(
                Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED;
        if (!granted) {
            if ("wake".equals(pendingVoiceAction)) {
                Store.setWakeWordEnabled(this, false);
                toast("من غير إذن المايك كلمة التنبيه مش هتشتغل");
            } else if ("profile".equals(pendingVoiceAction)) {
                setProfileStatus("من غير إذن المايك مش هنقدر نسجل صوت X AI. "
                        + "دوس «سجل صوت X AI» تاني ووافق لما أندرويد يسألك.");
            } else {
                setVoiceStatus("من غير إذن المايك مش هقدر أسمعك أو أسجل. "
                        + "دوس الزر تاني ووافق لما أندرويد يسألك.");
            }
            liveConversation = false;
            pendingVoiceAction = "";
            return;
        }
        if ("wake".equals(pendingVoiceAction)
                && !wakeNotificationsGranted()) {
            Store.setWakeWordEnabled(this, false);
            toast("كلمة التنبيه ما اشتغلتش: من غير إذن الإشعارات "
                    + "مش هيظهر الإشعار الثابت وزر الإيقاف، "
                    + "ومش هنسمع بره التطبيق من غيرهم.");
            pendingVoiceAction = "";
            return;
        }
        if ("record".equals(pendingVoiceAction)) startRecording();
        else if ("profile".equals(pendingVoiceAction)) startProfileRecording();
        else if ("wake".equals(pendingVoiceAction)) startWakeWord();
        else if ("live".equals(pendingVoiceAction)) startListening();
        pendingVoiceAction = "";
    }

    private void startListening() {
        if (!voiceMode || listening || sending || recording) return;
        final int listenGen = ++listenGeneration;
        WakeWordService.pause(this);
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            setVoiceStatus("التعرف على الصوت مش متاح على الجهاز ده. "
                    + "استخدم تسجيل الريكورد بدل الكلام اللايف.");
            liveConversation = false;
            return;
        }
        stopSpeech();
        if (recognizer == null) {
            recognizer = SpeechRecognizer.createSpeechRecognizer(this);
        }
        {
            // Fresh listener each session so its generation guard
            // always matches the current listen attempt.
            recognizer.setRecognitionListener(new RecognitionListener() {
                @Override public void onReadyForSpeech(Bundle params) {
                    if (listenGen != listenGeneration) return;
                    setVoiceStatus("سامعك، اتكلم.");
                }
                @Override public void onBeginningOfSpeech() {
                    if (listenGen != listenGeneration) return;
                    setVoiceStatus("سامعك…");
                }
                @Override public void onRmsChanged(float rmsdB) {
                    // The blue orb breathes with your actual voice
                    // level. Direct scale, not a new animator per
                    // callback (~10/sec churn on a mid-range phone).
                    if (voiceCircle == null || !listening
                            || reducedMotion) return;
                    float level = Math.max(0f, Math.min(1f,
                            (rmsdB + 2f) / 12f));
                    float scale = 1f + level * 0.13f;
                    voiceCircle.setScaleX(scale);
                    voiceCircle.setScaleY(scale);
                }
                @Override public void onBufferReceived(byte[] buffer) {}
                @Override public void onEndOfSpeech() {
                    if (listenGen != listenGeneration) return;
                    listening = false;
                    updateVoiceButtons();
                    setVoiceStatus("بحول كلامك لنص…");
                }
                @Override public void onError(int error) {
                    if (listenGen != listenGeneration) return;
                    listening = false;
                    updateVoiceButtons();
                    if (error == SpeechRecognizer.ERROR_NO_MATCH
                            || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
                        setVoiceStatus("ما سمعتش كلام واضح. دوس «اتكلم لايف» وحاول تاني.");
                    } else if (error == SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS) {
                        setVoiceStatus("إذن المايك مش مفعّل. دوس «اتكلم لايف» ووافق على الإذن.");
                    } else if (error == SpeechRecognizer.ERROR_RECOGNIZER_BUSY) {
                        setVoiceStatus("المايك مشغول لحظة. استنى ثانية وحاول تاني.");
                    } else if (error == SpeechRecognizer.ERROR_NETWORK
                            || error == SpeechRecognizer.ERROR_NETWORK_TIMEOUT
                            || error == SpeechRecognizer.ERROR_SERVER) {
                        setVoiceStatus("النت ضعيف والتعرف على الصوت وقف. "
                                + "سجل ريكورد وهيتفرغ على السيرفر، أو حاول لايف تاني.");
                    } else {
                        setVoiceStatus("التعرف على الصوت وقف (خطأ " + error
                                + "). جرب تاني أو سجل ريكورد.");
                    }
                    liveConversation = false;
                }
                @Override public void onResults(Bundle results) {
                    if (listenGen != listenGeneration || !voiceMode) return;
                    listening = false;
                    updateVoiceButtons();
                    ArrayList<String> heard = results.getStringArrayList(
                            SpeechRecognizer.RESULTS_RECOGNITION);
                    String message = heard == null || heard.isEmpty()
                            ? "" : heard.get(0).trim();
                    if (message.isEmpty()) {
                        setVoiceStatus("ما سمعتش كلام واضح. حاول تاني.");
                        liveConversation = false;
                        return;
                    }
                    if (voiceTranscript != null) {
                        voiceTranscript.setText("انت: " + message);
                    }
                    sendChatMessage(message, true);
                }
                @Override public void onPartialResults(Bundle partialResults) {
                    if (listenGen != listenGeneration || !voiceMode
                            || voiceTranscript == null) return;
                    ArrayList<String> heard = partialResults.getStringArrayList(
                            SpeechRecognizer.RESULTS_RECOGNITION);
                    if (heard != null && !heard.isEmpty()) {
                        String partial = "انت: " + heard.get(0);
                        if (!partial.equals(
                                voiceTranscript.getText().toString())) {
                            voiceTranscript.setText(partial);
                        }
                    }
                }
                @Override public void onEvent(int eventType, Bundle params) {}
            });
        }
        Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ar-EG");
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "ar-EG");
        intent.putExtra(RecognizerIntent.EXTRA_ONLY_RETURN_LANGUAGE_PREFERENCE, true);
        intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
        intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3);
        intent.putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, getPackageName());
        listening = true;
        updateVoiceButtons();
        setVoiceStatus("سامعك، اتكلم.");
        try {
            recognizer.startListening(intent);
        } catch (Exception e) {
            // Mic busy / recognizer died (common on OEM builds):
            // report instead of crashing the live screen.
            listening = false;
            liveConversation = false;
            updateVoiceButtons();
            setVoiceStatus("المايك مشغول أو التعرف على الصوت وقف. "
                    + "استنى ثانية ودوس «اتكلم لايف» تاني، أو سجل ريكورد.");
        }
    }

    private void stopListening() {
        listenGeneration++;
        liveConversation = false;
        if (recognizer != null && listening) recognizer.stopListening();
        listening = false;
        updateVoiceButtons();
        setVoiceStatus("وقفنا الاستماع. دوس «اتكلم لايف» لما تحب تكمل.");
    }

    private void startRecording() {
        if (recording || sending || listening) return;
        WakeWordService.pause(this);
        liveConversation = false;
        stopSpeech();
        try {
            recordFile = new File(getCacheDir(), "voice-note.m4a");
            recorder = Build.VERSION.SDK_INT >= 31
                    ? new MediaRecorder(this) : new MediaRecorder();
            recorder.setAudioSource(MediaRecorder.AudioSource.MIC);
            recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
            recorder.setAudioSamplingRate(32000);
            recorder.setAudioEncodingBitRate(64000);
            recorder.setOutputFile(recordFile.getAbsolutePath());
            // Hard caps below the server limit (15MB): 3 minutes and
            // 14MB, whichever comes first, then it sends itself.
            try { recorder.setMaxDuration(180000); } catch (Exception ignored) {}
            try { recorder.setMaxFileSize(14L * 1024 * 1024); }
            catch (Exception ignored) {}
            // At the cap MediaRecorder stops itself; without this
            // the 3-minute recording was thrown away as "too short".
            recorder.setOnInfoListener((mr, what, extra) -> {
                if (what == MediaRecorder
                        .MEDIA_RECORDER_INFO_MAX_DURATION_REACHED
                        || what == MediaRecorder
                        .MEDIA_RECORDER_INFO_MAX_FILESIZE_REACHED) {
                    runOnUiThread(this::stopRecordingAndSend);
                }
            });
            recorder.prepare();
            recorder.start();
            recording = true;
            final int recordGen = ++recordGeneration;
            updateVoiceButtons();
            final long recordStartedAt = System.currentTimeMillis();
            Runnable tick = new Runnable() {
                @Override public void run() {
                    if (!recording || recordGen != recordGeneration) return;
                    long seconds = (System.currentTimeMillis()
                            - recordStartedAt) / 1000;
                    setVoiceStatus("بسجل ريكورد… "
                            + String.format(Locale.US, "%d:%02d",
                                    seconds / 60, seconds % 60)
                            + " / 3:00 — دوس «وقف وابعت الريكورد» لما تخلص.");
                    uiHandler.postDelayed(this, 1000);
                }
            };
            tick.run();
            uiHandler.postDelayed(() -> {
                if (recording && recordGen == recordGeneration) {
                    setVoiceStatus("وصلنا لحد الريكورد، بنبعته دلوقتي…");
                    stopRecordingAndSend();
                }
            }, 180000);
        } catch (Exception e) {
            recording = false;
            releaseRecorder();
            setVoiceStatus("معرفناش نبدأ التسجيل: " + e.getMessage());
        }
    }

    private void stopRecordingAndSend() {
        if (!recording || recorder == null) return;
        recordGeneration++;
        try {
            recorder.stop();
        } catch (Exception e) {
            // stop() also throws when the recorder already stopped
            // itself at the duration/size cap — the file checks
            // below decide, a real recording is not discarded.
        }
        recording = false;
        releaseRecorder();
        updateVoiceButtons();
        if (recordFile == null || !recordFile.isFile()
                || recordFile.length() < 1024) {
            setVoiceStatus("التسجيل قصير أو فاضي. سجل جملة كاملة وحاول تاني.");
            return;
        }
        if (recordFile.length() > Api.MAX_AUDIO_BYTES) {
            setVoiceStatus("الريكورد أكبر من 15MB. سجل ريكورد أقصر.");
            return;
        }
        setVoiceStatus("ببعت الريكورد للسيرفر عشان يتفرغ…");
        sending = true;
        refreshComposerAction();
        final String noteSession = Store.session(this);
        final File noteFile = recordFile;
        io(() -> {
            try {
                if (!sessionStill(noteSession)) {
                    runOnUiThread(() -> {
                        sending = false;
                        refreshComposerAction();
                    });
                    return;
                }
                JSONObject reply = Api.uploadAudio(server(),
                        "/api/voice/transcribe?language=ar", noteFile,
                        "audio/mp4", "Bearer " + noteSession);
                String message = reply.optString("text", "").trim();
                runOnUiThread(() -> {
                    sending = false;
                    refreshComposerAction();
                    if (!sessionStill(noteSession)) return;
                    if (message.isEmpty()) {
                        setVoiceStatus("السيرفر ما طلعش كلام واضح من الريكورد.");
                        return;
                    }
                    if (voiceTranscript != null) {
                        voiceTranscript.setText("انت: " + message);
                    }
                    sendChatMessage(message, true);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    sending = false;
                    refreshComposerAction();
                    setVoiceStatus("معرفناش نفرغ الريكورد: " + e.getMessage());
                });
            }
        });
    }

    private void releaseRecorder() {
        if (recorder != null) {
            try { recorder.release(); } catch (Exception ignored) {}
            recorder = null;
        }
    }

    private void speak(String value, boolean continueLive) {
        speak(value, continueLive, null);
    }

    /**
     * Speak with the X AI server voice only (POST /api/voice/speak ->
     * MP3 -> MediaPlayer). Short sentences are queued and the next one
     * is prefetched while the current plays, so replies start fast.
     * On any server failure we say so plainly; there is deliberately
     * no fallback to the device/Google voice.
     */
    private void speak(String value, boolean continueLive, Runnable done) {
        String clean = spokenArabic(value);
        if (clean.isEmpty()) {
            if (done != null) done.run();
            else if (continueLive && liveConversation) maybeListenAgain();
            return;
        }
        if (muted) {
            if (done != null) done.run();
            else if (continueLive && liveConversation) maybeListenAgain();
            return;
        }
        boolean wasPreview = previewingDraft;
        stopSpeech();
        previewingDraft = wasPreview;
        activeSpeakVoice = wasPreview ? draftVoice : savedVoice();
        final int generation = speechGeneration;
        speechContinueLive = continueLive;
        speechDone = done;
        speechQueue.clear();
        speechQueue.addAll(shortSentences(clean));
        speaking = true;
        if (voiceMode) setVoiceState("بيتكلم");
        updateVoiceButtons();
        playNextSentence(generation, 0);
    }

    /** Sentence chunks for live playback: the first chunk is kept
     *  short (≤80 chars) so speech starts fast, later chunks are
     *  prefetched while it plays. Mirrors app/voice.py split. */
    private List<String> shortSentences(String clean) {
        List<String> out = new ArrayList<>();
        String[] parts = clean.split("(?<=[.!؟?،؛:])\\s+");
        int total = 0;
        for (String part : parts) {
            String sentence = part.trim();
            if (sentence.isEmpty()) continue;
            if (out.size() >= 5 || total + sentence.length() > 560) break;
            int limit = out.isEmpty() ? 80 : 170;
            while (sentence.length() > limit) {
                int cut = sentence.lastIndexOf(' ', limit);
                if (cut < limit / 3) cut = limit;
                out.add(sentence.substring(0, cut).trim());
                sentence = sentence.substring(cut).trim();
                limit = 170;
                if (out.size() >= 5) break;
            }
            if (!sentence.isEmpty() && out.size() < 5) out.add(sentence);
            total += sentence.length();
        }
        if (out.isEmpty()) out.add(clean.substring(0, Math.min(420, clean.length())));
        String joined = String.join(" ", out);
        if (joined.length() < clean.length() - 20) {
            out.add("والباقي مكتوب قدامك.");
        }
        return out;
    }

    private void playNextSentence(int generation, int index) {
        if (generation != speechGeneration) return;
        if (index >= speechQueue.size()) {
            speaking = false;
            previewingDraft = false;
            updateVoiceButtons();
            Runnable done = speechDone;
            speechDone = null;
            if (done != null) { done.run(); return; }
            if (voiceMode && speechContinueLive && liveConversation) {
                setVoiceStatus("دورك، سامعك.");
                maybeListenAgain();
            } else if (voiceMode) {
                setVoiceState("جاهز");
            }
            return;
        }
        File ready = prefetchedSpeech.remove(index);
        if (ready != null && ready.isFile() && ready.length() > 0) {
            playSpeechFile(generation, index, ready);
            prefetchSentence(generation, index + 1);
            return;
        }
        String sentence = speechQueue.get(index);
        io(() -> {
            try {
                File audio = fetchSpeakAudio(sentence,
                        "speak-" + generation + "-" + index + ".mp3");
                runOnUiThread(() -> {
                    if (generation != speechGeneration) return;
                    playSpeechFile(generation, index, audio);
                    prefetchSentence(generation, index + 1);
                });
            } catch (Exception e) {
                runOnUiThread(() -> speechFailed(generation, e));
            }
        });
    }

    private void prefetchSentence(int generation, int index) {
        if (index >= speechQueue.size() || prefetchedSpeech.containsKey(index)) return;
        String sentence = speechQueue.get(index);
        io(() -> {
            try {
                File audio = fetchSpeakAudio(sentence,
                        "speak-" + generation + "-" + index + ".mp3");
                runOnUiThread(() -> {
                    if (generation == speechGeneration) {
                        prefetchedSpeech.put(index, audio);
                    }
                });
            } catch (Exception ignored) {
                // The sequential path will retry and report honestly.
            }
        });
    }

    private void requestAudioFocus() {
        try {
            AudioManager am = (AudioManager)
                    getSystemService(Context.AUDIO_SERVICE);
            if (am == null) return;
            if (Build.VERSION.SDK_INT >= 26) {
                audioFocusRequest = new AudioFocusRequest.Builder(
                        AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                        .setOnAudioFocusChangeListener(change -> {
                            // A call / other media took focus: stop
                            // talking over it instead of competing.
                            if (change == AudioManager
                                            .AUDIOFOCUS_LOSS
                                    || change == AudioManager
                                            .AUDIOFOCUS_LOSS_TRANSIENT) {
                                runOnUiThread(() -> {
                                    if (speaking) {
                                        stopSpeech();
                                        if (voiceMode) {
                                            liveConversation = false;
                                            setVoiceStatus(
                                                    "وقفنا الصوت عشان تطبيق تاني أو مكالمة خدت الصوت.");
                                        }
                                    }
                                });
                            }
                        })
                        .setAudioAttributes(new AudioAttributes.Builder()
                                .setUsage(AudioAttributes.USAGE_MEDIA)
                                .setContentType(
                                        AudioAttributes.CONTENT_TYPE_SPEECH)
                                .build())
                        .build();
                am.requestAudioFocus(audioFocusRequest);
            }
        } catch (Exception ignored) {}
    }

    private void abandonAudioFocus() {
        try {
            AudioManager am = (AudioManager)
                    getSystemService(Context.AUDIO_SERVICE);
            if (am != null && audioFocusRequest != null
                    && Build.VERSION.SDK_INT >= 26) {
                am.abandonAudioFocusRequest(audioFocusRequest);
            }
            audioFocusRequest = null;
        } catch (Exception ignored) {}
    }

    private void playSpeechFile(int generation, int index, File audio) {
        releasePlayer();
        requestAudioFocus();
        try {
            player = new MediaPlayer();
            player.setAudioAttributes(new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build());
            player.setDataSource(audio.getAbsolutePath());
            player.setOnCompletionListener(mp -> {
                // Temp sentence files are single-use; cached short
                // phrases (voice-cache-*) stay for instant replay.
                if (!audio.getName().startsWith("voice-cache-")) {
                    audio.delete();
                }
                if (generation == speechGeneration) {
                    playNextSentence(generation, index + 1);
                }
            });
            player.setOnErrorListener((mp, what, extra) -> {
                speechFailed(generation, new IllegalStateException(
                        "معرفناش نشغل الصوت اللي وصل من السيرفر"));
                return true;
            });
            // prepareAsync: synchronous prepare() on the UI thread
            // can stall the live screen on slow storage. Speed/pitch
            // were applied by the server; never re-apply them here.
            final MediaPlayer preparedPlayer = player;
            player.setOnPreparedListener(mp -> {
                if (generation == speechGeneration
                        && preparedPlayer == player) {
                    try { mp.start(); } catch (Exception ignored) {}
                    if (voiceMode) setVoiceState("بيتكلم");
                }
            });
            player.prepareAsync();
        } catch (Exception e) {
            speechFailed(generation, e);
        }
    }

    private void speechFailed(int generation, Exception e) {
        if (generation != speechGeneration) return;
        speaking = false;
        previewingDraft = false;
        speechQueue.clear();
        prefetchedSpeech.clear();
        releasePlayer();
        updateVoiceButtons();
        String message = "صوت X AI من السيرفر مش متاح دلوقتي: "
                + e.getMessage()
                + ". الرد مكتوب قدامك، ومش هستخدم صوت جوجل بداله.";
        if (voiceMode) {
            liveConversation = false;
            setVoiceStatus(message);
            setVoiceState("جاهز");
        } else {
            setProfileStatus(message);
            toast(message);
        }
        Runnable done = speechDone;
        speechDone = null;
        // Wake greeting failed: still listen / run the command.
        if (done != null) done.run();
    }

    /** Common live phrases, mirrored from app/voice.py COMMON_PHRASES. */
    private static final String[] COMMON_PHRASES = {
            "أهلًا عايز إيه؟", "سامعك، اتكلم.", "تمام، سامعك، اتكلم.",
            "دورك، سامعك.", "استنى شوية، لسه بيفكر.",
            "ما سمعتش كلام واضح، حاول تاني.", "حاضر، بجهز الرد.",
            "تمام، خلصت."};

    /** Warm server + local cache with the live phrases, once, quietly.
     *  The wake greeting then plays instantly instead of waiting. */
    private void prewarmVoiceCache() {
        if (voicePrewarmed || Store.session(this).isEmpty()) return;
        // Never spend metered/weak data warming phrases the user may
        // not use; live fetches on demand then.
        if (!isOnline() || isMeteredOrWeak()) return;
        voicePrewarmed = true;
        activeSpeakVoice = savedVoice();
        uiHandler.postDelayed(() -> io(() -> {
            for (int i = 0; i < Math.min(3, COMMON_PHRASES.length); i++) {
                try {
                    fetchSpeakAudio(COMMON_PHRASES[i], "prewarm.mp3");
                } catch (Exception ignored) {
                    break;  // offline: live will fetch on demand
                }
            }
        }), 2500);
    }

    private int effectiveRatePercent() {
        return Math.max(-50, Math.min(50,
                Math.round((effectiveSpeed() - 1f) * 100f)));
    }

    private int effectivePitchHz() {
        // Slider ratio 1.23 == the owner tone's +28Hz on Shakir.
        return Math.max(-50, Math.min(50,
                Math.round((effectivePitch() - 1f) * 122f)));
    }

    /** POST /api/voice/speak (or /preview for a draft) -> MP3 file.
     *  Voice + speed + pitch + energy all go to the server, which
     *  synthesizes the Egyptian voice (never Google/device TTS);
     *  short phrases are cached locally by voice+settings+text. */
    private File fetchSpeakAudio(String text, String fileName) throws Exception {
        // Snapshot every mutable input on the calling thread first:
        // prefetch/prewarm run on IO threads while the user may be
        // changing voice settings, and a torn read could cache
        // preview audio under the saved voice (or vice versa).
        final boolean preview = previewingDraft;
        final String voiceName = voiceServerName(activeSpeakVoice);
        final int rate = effectiveRatePercent();
        final int pitch = effectivePitchHz();
        final int energy = effectiveEnergy();
        final String speakSession = Store.session(this);
        String endpoint = preview ? "/api/voice/preview" : "/api/voice/speak";
        String cacheKey = endpoint + "|" + voiceName
                + "|" + rate + "|" + pitch
                + "|" + energy + "|" + text;
        if (text.length() <= 140) {
            File cached = speechFileCache.get(cacheKey);
            if (cached != null && cached.isFile() && cached.length() >= 1024
                    && cached.length() <= 8L * 1024 * 1024) {
                return cached;
            }
            File onDisk = new File(getCacheDir(),
                    "voice-cache-" + Integer.toHexString(cacheKey.hashCode())
                            + ".mp3");
            if (onDisk.isFile() && onDisk.length() >= 1024
                    && onDisk.length() <= 8L * 1024 * 1024) {
                speechFileCache.put(cacheKey, onDisk);
                return onDisk;
            }
            if (onDisk.isFile()) onDisk.delete();
            fileName = onDisk.getName();
            trimSpeechCache();
        }
        JSONObject body = new JSONObject().put("text", text)
                .put("voice", voiceName)
                .put("rate_percent", rate)
                .put("pitch_hz", pitch)
                .put("energy", energy)
                .put("use_personal_voice", !preview);
        String session = speakSession;
        byte[] bytes = Api.postBytes(server(), endpoint, body,
                session == null || session.isEmpty()
                        ? "" : "Bearer " + session,
                "audio/mpeg", 8 * 1024 * 1024);
        if (bytes.length < 1024 || !looksLikeMp3(bytes)) {
            throw new IllegalStateException(
                    "السيرفر ما بعتش صوت صالح للتشغيل");
        }
        File audio = new File(getCacheDir(), fileName);
        try (FileOutputStream out = new FileOutputStream(audio)) {
            out.write(bytes);
        }
        if (text.length() <= 140) speechFileCache.put(cacheKey, audio);
        return audio;
    }

    /** Bound the on-disk phrase cache (~24 files) so cache storage
     *  cannot grow forever on the phone. */
    private void trimSpeechCache() {
        try {
            File[] files = getCacheDir().listFiles((dir, name) ->
                    name.startsWith("voice-cache-") && name.endsWith(".mp3"));
            if (files == null || files.length <= 24) return;
            java.util.Arrays.sort(files, (a, b) -> Long.compare(
                    a.lastModified(), b.lastModified()));
            for (int i = 0; i < files.length - 24; i++) files[i].delete();
            if (speechFileCache.size() > 24) speechFileCache.clear();
        } catch (Exception ignored) {}
    }

    private boolean looksLikeMp3(byte[] bytes) {
        if (bytes.length >= 3 && bytes[0] == 'I' && bytes[1] == 'D'
                && bytes[2] == '3') return true;
        return bytes.length >= 2 && (bytes[0] & 0xFF) == 0xFF
                && (bytes[1] & 0xE0) == 0xE0;
    }

    private void releasePlayer() {
        if (player != null) {
            try { player.stop(); } catch (Exception ignored) {}
            try { player.release(); } catch (Exception ignored) {}
            player = null;
        }
        abandonAudioFocus();
    }

    /** Stop server-voice playback immediately (barge-in / mute / exit). */
    private void stopSpeech() {
        speechGeneration++;
        speaking = false;
        previewingDraft = false;
        speechQueue.clear();
        prefetchedSpeech.clear();
        speechDone = null;
        releasePlayer();
        updateVoiceButtons();
    }

    /** Make written Arabic easier to say in an Egyptian voice. */
    private String spokenArabic(String value) {
        String out = value == null ? "" : value;
        out = out.replaceAll("```[\\s\\S]*?```", " ");
        out = out.replaceAll("https?://\\S+", " ");
        out = out.replaceAll("[#*_`>|~]", " ");
        out = out.replace("X AI", "إكس إيه آي");
        // Replies from an older server may still carry the old name.
        out = out.replace("YOUSSEF AI", "إكس إيه آي");
        out = out.replaceAll("\\s+", " ").trim();
        return out;
    }

    private void maybeListenAgain() {
        uiHandler.postDelayed(() -> {
            if (voiceMode && liveConversation && !muted && !sending) startListening();
        }, 450);
    }

    private void stopVoice() {
        listenGeneration++;
        recordGeneration++;
        liveConversation = false;
        if (recognizer != null) {
            try { recognizer.cancel(); } catch (Exception ignored) {}
        }
        listening = false;
        if (recording && recorder != null) {
            try { recorder.stop(); } catch (Exception ignored) {}
            recording = false;
            releaseRecorder();
        }
        stopSpeech();
        updateVoiceButtons();
        setVoiceStatus("وقفنا الصوت. دوس «اتكلم لايف» أو «سجل ريكورد» لما تحب.");
    }

    private void updateVoiceButtons() {
        if (voiceTalkButton != null) {
            voiceTalkButton.setText(speaking ? "✋ قاطع واتكلم"
                    : listening ? "⏹ وقف الاستماع" : "🎙 اتكلم لايف");
        }
        if (voiceRecordButton != null) {
            voiceRecordButton.setText(recording
                    ? "⏹ وقف وابعت الريكورد" : "⏺ سجل ريكورد");
        }
    }

    private void setVoiceStatus(String value) {
        if (voiceStatus != null) {
            voiceStatus.setText(value);
            // Announce status changes, not every ticker second and
            // not the full spoken answer (the server voice is
            // already saying it; the text stays navigable).
            String v0 = value == null ? "" : value;
            String key = v0.replaceAll("[0-9]+", "#");
            if (v0.length() <= 140 && !key.equals(lastVoiceAnnounce)) {
                lastVoiceAnnounce = key;
                voiceStatus.announceForAccessibility(v0);
            }
        }
        String v = value == null ? "" : value;
        if (v.contains("معرفناش") || v.contains("مش متاح")
                || v.contains("وقف (خطأ") || v.contains("من غير إذن")) {
            setVoiceState("خطأ");
        } else if (v.contains("سامعك") || v.contains("دورك")) setVoiceState("بيسمع");
        else if (v.contains("بيفكر") || v.contains("بحول كلامك")
                || v.contains("ببعت الريكورد")) setVoiceState("بيفكر");
        else if (v.contains("بيرد")) setVoiceState("بيتكلم");
        else if (voiceMode && !speaking) setVoiceState("جاهز");
    }

    @Override protected void onPause() {
        super.onPause();
        if (draftSaveTask != null) {
            uiHandler.removeCallbacks(draftSaveTask);
            draftSaveTask.run();
            draftSaveTask = null;
        }
        if (externalActivityExpected) {
            // Picker/camera/permission/settings we launched: keep
            // live state and keep the wake microphone paused behind
            // the camera instead of resuming it.
            return;
        }
        if (voiceMode) stopVoice();
        // Back to listening for «إكس ايه آي» from any other app.
        WakeWordService.resume(this);
    }

    @Override public void onTrimMemory(int level) {
        super.onTrimMemory(level);
        if (level >= 10) {  // TRIM_MEMORY_RUNNING_LOW
            // Drop in-memory speech cache/prefetch under pressure;
            // files stay on disk and re-cache on demand.
            speechFileCache.clear();
            prefetchedSpeech.clear();
        }
    }

    @Override protected void onDestroy() {
        // A live stream must not outlive the activity: its socket
        // keeps the server generating and its callbacks would paint
        // into a dead hierarchy.
        chatGeneration++;
        sending = false;
        pendingUserText = "";
        if (activeStream != null) {
            activeStream.cancel();
            activeStream = null;
        }
        listenGeneration++;
        recordGeneration++;
        profileRecordGeneration++;
        uiHandler.removeCallbacksAndMessages(null);
        if (networkCallback != null) {
            try {
                ConnectivityManager cm = (ConnectivityManager)
                        getSystemService(Context.CONNECTIVITY_SERVICE);
                if (cm != null) cm.unregisterNetworkCallback(networkCallback);
            } catch (Exception ignored) {}
            networkCallback = null;
        }
        if (recognizer != null) {
            try { recognizer.cancel(); } catch (Exception ignored) {}
            try { recognizer.destroy(); } catch (Exception ignored) {}
            recognizer = null;
        }
        listening = false;
        if (recording && recorder != null) {
            try { recorder.stop(); } catch (Exception ignored) {}
            recording = false;
        }
        stopSpeech();
        if (profileRecording && profileRecorder != null) {
            try { profileRecorder.stop(); } catch (Exception ignored) {}
            profileRecording = false;
            try { profileRecorder.release(); } catch (Exception ignored) {}
            profileRecorder = null;
        }
        releaseRecorder();
        super.onDestroy();
    }

    // ------------------------------------------------------------ settings
    // Key card replaces the old single /api/settings/groq-key field.
    private void gamingCommand(String command, TextView status) {
        if (!actionsInFlight.add("gaming")) return;
        status.setText("بننفذ: " + command + " …");
        final String session = Store.session(this);
        io(() -> {
            try {
                JSONObject reply = Api.post(server(), "/api/gaming/command",
                        new JSONObject().put("command", command),
                        "Bearer " + session);
                runOnUiThread(() -> {
                    actionsInFlight.remove("gaming");
                    status.setText("الحالة: " + reply.optString("status")
                            + "\n" + reply.optString("report"));
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    actionsInFlight.remove("gaming");
                    status.setText("ما اتنفذش: " + e.getMessage());
                });
            }
        });
    }

    private void gamingStop(TextView status) {
        final String session = Store.session(this);
        io(() -> {
            try {
                Api.post(server(), "/api/gaming/stop",
                        new JSONObject().put("stopped", true),
                        "Bearer " + session);
                runOnUiThread(() -> status.setText("⛔ وكيل الألعاب موقوف."));
            } catch (Exception e) {
                runOnUiThread(() -> status.setText(
                        "الإيقاف فشل: " + e.getMessage()));
            }
        });
    }

    private void gamingCompatibility(TextView status) {
        if (!actionsInFlight.add("gaming-compat")) return;
        status.setText("⏳ بفحص توافق eFootball والهاتف الافتراضي…");
        final String session = Store.session(this);
        io(() -> {
            try {
                JSONObject reply = Api.get(server(),
                        "/api/devices/virtual/android/efootball-compatibility",
                        "Bearer " + session);
                String msg = reply.optBoolean("device_ready")
                        ? "✅ جهاز Android جاهز. eFootball مثبت: "
                                + reply.optBoolean("efootball_installed")
                        : "⚠ مفيش Android افتراضي شغال على الاستضافة الحالية "
                                + "(محتاج KVM). التفاصيل في التقرير.";
                runOnUiThread(() -> status.setText(msg));
            } catch (Exception e) {
                runOnUiThread(() -> status.setText("❌ الفحص فشل: " + e.getMessage()));
            } finally {
                actionsInFlight.remove("gaming-compat");
            }
        });
    }

    private void gamingRefresh(TextView status) {
        final String session = Store.session(this);
        io(() -> {
            try {
                JSONObject reply = Api.get(server(), "/api/gaming/status",
                        "Bearer " + session);
                JSONObject va = reply.optJSONObject("virtual_android");
                String blockers = va == null ? ""
                        : va.optJSONArray("blockers") == null ? ""
                        : va.optJSONArray("blockers").toString();
                runOnUiThread(() -> status.setText(
                        "هاتف افتراضي ممكن: "
                                + (va != null && va.optBoolean("possible"))
                                + " · شغال: "
                                + (va != null && va.optBoolean("running"))
                                + "\nهاتف مقترن: "
                                + reply.optJSONObject("paired_phone")
                                        .optInt("devices")
                                + (blockers.isEmpty() || "[]".equals(blockers)
                                        ? "" : "\nالعوائق: " + blockers)));
            } catch (Exception e) {
                runOnUiThread(() -> status.setText(
                        "الحالة مش معروفة: " + e.getMessage()));
            }
        });
    }

    private void showSettings() {
        enterScreen("settings");
        voiceMode = false;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("الإعدادات",
                "حسابك ومفاتيحك وتحكمك في التليفون، كل حاجة في مكانها.",
                "رجوع للشات", v -> showChat()));
        // Quick actions first: owner/agent/control must not be buried
        // under voice + keys on a long settings scroll.
        LinearLayout quickRow = row(Gravity.CENTER);
        if (Store.isAdminOrOwner(this)) {
            Button quickOwner = primaryButton("👑 المالك");
            quickOwner.setOnClickListener(v -> showOwnerPanel());
            quickRow.addView(quickOwner, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            quickRow.addView(spacer(dp(8)));
        }
        Button quickAgent = secondaryButton("🤖 الوكيل والموافقات");
        quickAgent.setOnClickListener(v -> showAgentPanel());
        quickRow.addView(quickAgent, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        quickRow.addView(spacer(dp(8)));
        Button quickLive = secondaryButton("🎙 لايف");
        quickLive.setOnClickListener(v -> showVoice());
        quickRow.addView(quickLive, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        root.addView(quickRow, match());
        if (Store.paired(this)) {
            Button quickStop = Store.stopped(this)
                    ? secondaryButton("▶ التحكم موقوف — شغّله")
                    : dangerButton("⛔ إيقاف فوري لتحكم التليفون");
            quickStop.setOnClickListener(v ->
                    setPhoneControlStopped(!Store.stopped(this),
                            this::showSettings));
            root.addView(quickStop, match());
        }

        // Gaming Agent: virtual Android / paired phone, honest status.
        LinearLayout gaming = card();
        gaming.addView(sectionHeader("🎮", "وكيل الألعاب والهاتف الافتراضي",
                "أوامر عربي لـeFootball: فتح، Division، مهام يومية. "
                        + "من غير أتمتة مباريات أونلاين ولا كلمة سر في الشات."));
        TextView gamingStatus = text("الحالة لسه ما اتجابتش.", 14, MUTED, false);
        gaming.addView(gamingStatus);
        String[][] gamingCmds = {
                {"🎮 افتح eFootball", "افتح eFootball"},
                {"🏆 ادخل Division", "افتح eFootball وادخل Division"},
                {"📋 المهام اليومية", "افحص المهام اليومية في eFootball"},
                {"📈 اعرض تقدمي", "اعرض تقدمي ونتائج اللعب في eFootball"}};
        for (String[] cmd : gamingCmds) {
            Button b = secondaryButton(cmd[0]);
            b.setOnClickListener(v -> gamingCommand(cmd[1], gamingStatus));
            gaming.addView(b, match());
        }
        Button gamingStop = dangerButton("⛔ إيقاف فوري لوكيل الألعاب");
        gamingStop.setOnClickListener(v -> gamingStop(gamingStatus));
        gaming.addView(gamingStop, match());
        Button gamingCompat = secondaryButton("🧪 توافق eFootball والهاتف الافتراضي");
        gamingCompat.setOnClickListener(v -> gamingCompatibility(gamingStatus));
        gaming.addView(gamingCompat, match());
        Button gamingRefresh = secondaryButton("🔄 حالة الهاتف الافتراضي");
        gamingRefresh.setOnClickListener(v -> gamingRefresh(gamingStatus));
        gaming.addView(gamingRefresh, match());
        root.addView(gaming, match());

        // Appearance: Dark / Light / System, X AI palette either way.
        LinearLayout appearance = card();
        appearance.addView(sectionHeader("◐", "المظهر",
                "غامق أو فاتح أو حسب جهازك. الاختيار بيتحفظ على التليفون."));
        LinearLayout themeRow = row(Gravity.CENTER);
        String[][] themeOptions = {{"dark", "🌙 غامق"},
                {"light", "☀ فاتح"}, {"system", "◐ الجهاز"}};
        for (String[] option : themeOptions) {
            Button chip = segmentButton(option[1]);
            styleSegment(chip, option[0].equals(themeMode));
            chip.setOnClickListener(v -> setThemeMode(option[0]));
            themeRow.addView(chip, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }
        appearance.addView(themeRow, match());
        root.addView(appearance, match());

        // Profile card.
        LinearLayout profile = card();
        LinearLayout profileRow = row(Gravity.CENTER_VERTICAL);
        profileRow.addView(avatarCircle(Store.name(this), 54));
        profileRow.addView(spacer(dp(12)));
        LinearLayout profileText = column();
        TextView profileName = text(Store.name(this), 19, WHITE, true);
        profileName.setPadding(0, 0, 0, 0);
        profileText.addView(profileName);
        TextView profileSub = text("السن: " + Store.age(this)
                + (Store.email(this).isEmpty() ? " · حساب ضيف"
                        : " · " + Store.email(this)), 13, MUTED, false);
        profileSub.setPadding(0, 0, 0, 0);
        profileText.addView(profileSub);
        profileRow.addView(profileText, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        if (Store.isOwner(this)) {
            profileRow.addView(pill("👑 المالك", Color.WHITE, GREEN));
        }
        profile.addView(profileRow);
        root.addView(profile, match());

        // ---- حسابي ----
        LinearLayout account = card();
        account.addView(sectionHeader("👤", "حسابي — الدخول بالإيميل",
                Store.email(this).isEmpty()
                        ? "انت داخل كضيف. سجل بإيميلك عشان حسابك يبقى ثابت، "
                          + "ولو إيميلك هو إيميل المالك هتظهر لك لوحة المالك."
                        : "الإيميل: " + Store.email(this)
                          + (Store.isOwner(this) ? "  👑 صاحب المشروع" : "")));
        TextView accountLine = text("", 14, MUTED, false);
        account.addView(accountLine);
        TextView accError = text("", 14, DANGER, false);
        addAccountForms(account, accError);
        account.addView(accError);
        Button ownerPanel = primaryButton("👑 لوحة المالك — كل المستخدمين والمحادثات");
        ownerPanel.setVisibility(Store.isOwner(this) ? View.VISIBLE : View.GONE);
        ownerPanel.setOnClickListener(v -> showOwnerPanel());
        account.addView(ownerPanel, match());
        Button agentPanel = secondaryButton("🤖 الوكيل والمهام والموافقات");
        agentPanel.setOnClickListener(v -> showAgentPanel());
        account.addView(agentPanel, match());
        account.addView(text("تنبيه خصوصية: إدارة خدمة X AI (صاحب "
                + "المشروع) قد تطلع على الحسابات والمحادثات لأغراض "
                + "التشغيل والأمان والدعم، وكل اطلاع بيتسجل.",
                13, MUTED, false));
        root.addView(account, match());
        // Refresh owner flag from the server (never trusted from the phone).
        final String settingsSession = Store.session(this);
        final int settingsGeneration = screenGeneration;
        io(() -> {
            try {
                JSONObject me = Api.get(server(), "/api/users/me",
                        "Bearer " + settingsSession);
                if (!sessionStill(settingsSession)) return;
                String mail = me.optString("email", "");
                if (mail.isEmpty() && me.optString("username", "").contains("@"))
                    mail = me.optString("username");
                final boolean owner = me.optBoolean("is_owner", false);
                Store.saveRole(this, me.optString("effective_role", "user"));
                final String mailFinal = mail;
                if (!mail.isEmpty() || owner) Store.saveAccount(this, mail, owner);
                runOnUiThread(() -> {
                    if (settingsGeneration != screenGeneration
                            || !sessionStill(settingsSession)) return;
                    ownerPanel.setVisibility(Store.isAdminOrOwner(this) ? View.VISIBLE : View.GONE);
                    refreshOwnerVoiceSlot(owner);
                    if (!mailFinal.isEmpty()) accountLine.setText("الإيميل: " + mailFinal
                            + (owner ? "  👑 صاحب المشروع" : ""));
                });
            } catch (Exception ignored) {}
        });

        // ---- صوت X AI: اختيار المستخدم ----
        root.addView(voiceChoiceCard(), match());

        // ---- صوت X AI — للمالك فقط ----
        // Normal users never see this section and cannot record,
        // change or delete the general X AI voice. Only the owner
        // does; the owner's voice is the X AI voice for everyone.
        ownerVoiceSlot = column();
        root.addView(ownerVoiceSlot, match());
        refreshOwnerVoiceSlot(Store.isOwner(this));

        // ---- رابط السيرفر ----
        root.addView(endpointCard(false), match());

        // ---- المفاتيح ----
        LinearLayout keys = card();
        keys.addView(sectionHeader("🔑", "المفاتيح المتاحة (اختياري)",
                "مفتاح Groq (اختياري) وغيره. كل خانة زي كلمة السر: الصق "
                + "المفتاح واحفظ، وهيتحفظ مشفر على السيرفر لحسابك ومش "
                + "هيظهر تاني. من غير أي مفتاح الذكاء المجاني شغال برضه."));
        String[][] keyFields = {
            {"groq", "مفتاح Groq", "ذكاء أسرع وتفريغ ريكورد"},
            {"openrouter", "مفتاح OpenRouter", "نماذج مجانية احتياطية"},
            {"gemini", "مفتاح Gemini", "ذكاء Google بحدود مجانية"},
            {"agnes", "مفتاح Agnes", "فيديو سينمائي وأنمي حقيقي 720p مجاني حاليًا بحدود"},
            {"magic_hour", "مفتاح Magic Hour", "فيديو سينمائي وأنمي احتياطي بحدود مجانية"},
        };
        // Server-side database credentials are deliberately not
        // collectable in the app: they belong in server configuration
        // only, never on a phone.
        java.util.Map<String, TextView> keyStatus = new java.util.HashMap<>();
        for (String[] field : keyFields) {
            String provider = field[0];
            LinearLayout keyRow = row(Gravity.CENTER_VERTICAL);
            LinearLayout keyText = column();
            TextView keyName = text(field[1], 16, WHITE, true);
            keyName.setPadding(0, dp(8), 0, 0);
            keyText.addView(keyName);
            TextView keySub = text(field[2], 13, MUTED, false);
            keySub.setPadding(0, 0, 0, dp(4));
            keyText.addView(keySub);
            keyRow.addView(keyText, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            TextView statusLine = pill("…", MUTED, CARD2);
            keyStatus.put(provider, statusLine);
            keyRow.addView(statusLine);
            keys.addView(keyRow, match());
            EditText keyInput = input("الصق " + field[1] + " هنا",
                    InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
            keys.addView(keyInput, match());
            Button save = secondaryButton("حفظ " + field[1]);
            save.setOnClickListener(v -> {
                String value = keyInput.getText().toString().trim();
                if (value.isEmpty()) { toast("الصق المفتاح الأول"); shake(keyInput); return; }
                save.setEnabled(false);
                save.setText("بيتحفظ…");
                final String keySession = Store.session(this);
                io(() -> {
                    try {
                        if (!sessionStill(keySession)) {
                            throw new IllegalStateException(
                                    "اتغير الحساب، المفتاح ما اتحفظش");
                        }
                        JSONObject body = new JSONObject()
                                .put("provider", provider).put("key", value);
                        Api.post(server(), "/api/settings/keys-card", body,
                                "Bearer " + keySession);
                        runOnUiThread(() -> {
                            keyInput.setText("");
                            stylePill(statusLine, "محفوظ ✓", GREEN, GREEN_SOFT);
                            save.setEnabled(true);
                            save.setText("حفظ " + field[1]);
                            toast("اتحفظ واشتغل");
                        });
                    } catch (Exception e) {
                        runOnUiThread(() -> {
                            stylePill(statusLine, "ما اتحفظش", DANGER,
                                    Color.rgb(254, 226, 226));
                            save.setEnabled(true);
                            save.setText("حفظ " + field[1]);
                            toast("الحفظ فشل: " + e.getMessage());
                        });
                    }
                });
            });
            LinearLayout keyActions = row(Gravity.CENTER);
            keyActions.addView(save, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 2));
            keyActions.addView(spacer(dp(8)));
            Button eye = secondaryButton("👁 إظهار");
            eye.setContentDescription("إظهار أو إخفاء المفتاح قبل الحفظ");
            eye.setOnClickListener(v -> {
                boolean hidden = (keyInput.getInputType()
                        & InputType.TYPE_TEXT_VARIATION_PASSWORD) != 0;
                keyInput.setInputType(InputType.TYPE_CLASS_TEXT
                        | (hidden ? InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                                  : InputType.TYPE_TEXT_VARIATION_PASSWORD));
                keyInput.setSelection(keyInput.getText().length());
                eye.setText(hidden ? "🙈 إخفاء" : "👁 إظهار");
            });
            keyActions.addView(eye, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            keyActions.addView(spacer(dp(8)));
            Button deleteKey = dangerButton("حذف المحفوظ");
            deleteKey.setOnClickListener(v -> confirmAction(
                    "حذف " + field[1] + "؟",
                    "المفتاح المحفوظ هيتمسح من حسابك على السيرفر، "
                            + "والخدمة اللي بيستخدمها ممكن تقف لحد ما تحط مفتاح جديد.",
                    "أيوه، احذف", () -> {
                deleteKey.setEnabled(false);
                final String deleteKeySession = Store.session(this);
                io(() -> {
                    try {
                        if (!sessionStill(deleteKeySession)) {
                            throw new IllegalStateException(
                                    "اتغير الحساب، الحذف ما اتنفذش");
                        }
                        Api.delete(server(), "/api/settings/keys/" + provider,
                                "Bearer " + deleteKeySession);
                        runOnUiThread(() -> {
                            stylePill(statusLine, "مش محفوظ", MUTED, CARD2);
                            deleteKey.setEnabled(true);
                            toast("اتحذف المفتاح المحفوظ");
                        });
                    } catch (Exception e) {
                        runOnUiThread(() -> {
                            deleteKey.setEnabled(true);
                            toast("الحذف فشل: " + e.getMessage());
                        });
                    }
                });
                    }));
            keyActions.addView(deleteKey, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            keys.addView(keyActions, match());
            keys.addView(divider());
        }
        root.addView(keys, match());
        io(() -> {
            try {
                JSONObject reply = Api.get(server(), "/api/settings/keys-card",
                        "Bearer " + settingsSession);
                if (!sessionStill(settingsSession)) return;
                org.json.JSONArray fields = reply.optJSONArray("fields");
                runOnUiThread(() -> {
                    if (fields == null) return;
                    for (int i = 0; i < fields.length(); i++) {
                        JSONObject f = fields.optJSONObject(i);
                        if (f == null) continue;
                        TextView line = keyStatus.get(f.optString("provider"));
                        if (line != null) {
                            if (f.optBoolean("saved", false)) {
                                stylePill(line, "محفوظ ✓", GREEN, GREEN_SOFT);
                            } else {
                                stylePill(line, "مش محفوظ", MUTED, CARD2);
                            }
                        }
                    }
                });
            } catch (Exception ignored) {
                runOnUiThread(() -> {
                    for (TextView line : keyStatus.values())
                        stylePill(line, "مش معروفة", AMBER, Color.rgb(254, 243, 199));
                });
            }
        });

        // ---- كلمة التنبيه ----
        LinearLayout wake = card();
        wake.addView(sectionHeader("🗣", "كلمة التنبيه — «إكس ايه آي»",
                "اختياري ومقفول لحد ما تشغله بنفسك: لو شغلته، التطبيق "
                + "هيسمع بالمايك طول الوقت عشان لما تقول «إكس ايه آي» "
                + "(أو الاسم القديم «يوسف ايه آي») من أي مكان يفتح اللايف "
                + "ويرد بصوت السيرفر «أهلًا عايز إيه؟» وبعدها يسمع طلبك "
                + "وينفذه. هيظهر إشعار ثابت طول ما هو شغال وتقدر توقفه منه "
                + "أو من هنا في أي وقت، وعشان كده تشغيله محتاج إذن "
                + "المايك وإذن الإشعارات مع بعض — من غير الإشعار الثابت "
                + "وزر الإيقاف مش هنسمع بره التطبيق. "
                + "تنبيه: الاستماع المستمر بيستهلك "
                + "بطارية وبيانات، والتعرف على الصوت بتاع أندرويد ممكن "
                + "يعالج الصوت حسب قواعد خدمة الصوت في جهازك، وأندرويد "
                + "ممكن يوقف الخدمة لوحده لتوفير البطارية أو لو تطبيق تاني "
                + "احتاج المايك، وساعتها شغلها من هنا تاني."));
        LinearLayout wakeRow = row(Gravity.CENTER_VERTICAL);
        TextView wakeStatus = pill("", MUTED, CARD2);
        wakeRow.addView(wakeStatus);
        wake.addView(wakeRow, match());
        Button wakeToggle = primaryButton("");
        Runnable refreshWake = () -> {
            boolean on = Store.wakeWordEnabled(this);
            wakeToggle.setText(on ? "إيقاف كلمة التنبيه"
                    : "تشغيل كلمة التنبيه «إكس ايه آي»");
            stylePill(wakeStatus, on ? "● شغالة" : "○ مقفولة",
                    on ? GREEN : MUTED, on ? GREEN_SOFT : CARD2);
        };
        wakeToggle.setOnClickListener(v -> {
            if (Store.wakeWordEnabled(this)) {
                Store.setWakeWordEnabled(this, false);
                WakeWordService.stop(this);
                toast("كلمة التنبيه اتقفلت");
            } else {
                ensureMicPermission("wake");
            }
            refreshWake.run();
            uiHandler.postDelayed(refreshWake, 900);
        });
        wake.addView(wakeToggle, match());
        refreshWake.run();
        root.addView(wake, match());

        // ---- التحكم في التليفون ----
        LinearLayout phone = card();
        phone.addView(sectionHeader("📱", "التحكم في التليفون",
                "اختياري: اقرن تليفونك عشان X AI يفتح تطبيقات ويكتب بإذنك. "
                + "تقدر توقفه أو تلغي الإقران في أي وقت، وإرسال أي رسالة "
                + "محتاج تأكيدك الأول. eFootball بيفتح بس من هنا؛ "
                + "التنقل واللعب جواه بإيدك انت، عشان حماية حسابك "
                + "من الحظر — مش لعب مستقل من X AI."));
        TextView status = pill("", MUTED, CARD2);
        settingsControlStatus = status;
        LinearLayout statusRow = row(Gravity.START);
        statusRow.addView(status);
        phone.addView(statusRow, match());
        Button createPairing = primaryButton("إنشاء رمز إقران");
        phone.addView(createPairing, match());
        LinearLayout codeCard = column();
        codeCard.setGravity(Gravity.CENTER_HORIZONTAL);
        codeCard.setPadding(dp(4), dp(14), dp(4), dp(14));
        codeCard.setBackgroundColor(Color.TRANSPARENT);
        codeCard.setVisibility(View.GONE);
        TextView pairingCode = text("", 44, GREEN, true);
        pairingCode.setGravity(Gravity.CENTER);
        pairingCode.setLetterSpacing(0.18f);
        pairingCode.setPadding(0, 0, 0, 0);
        codeCard.addView(pairingCode, match());
        TextView pairingExpiry = text("", 14, MUTED, false);
        pairingExpiry.setGravity(Gravity.CENTER);
        codeCard.addView(pairingExpiry, match());
        phone.addView(codeCard, match());
        Button copyPairing = secondaryButton("نسخ الرمز");
        copyPairing.setVisibility(View.GONE);
        phone.addView(copyPairing, match());
        EditText code = input("رمز الإقران (6 أرقام)",
                InputType.TYPE_CLASS_NUMBER);
        code.setGravity(Gravity.CENTER);
        phone.addView(code, match());
        final String[] createdPairingCode = {""};
        createPairing.setOnClickListener(v -> {
            createPairing.setEnabled(false);
            createPairing.setText("بيتعمل الرمز…");
            final String pairingSession = Store.session(this);
            io(() -> {
                try {
                    if (!sessionStill(pairingSession)) {
                        throw new IllegalStateException(
                                "اتغير الحساب، الرمز ما اتعملش");
                    }
                    JSONObject reply = Api.post(server(), "/api/phone/pairing",
                            new JSONObject(), "Bearer " + pairingSession);
                    String created = reply.getString("code");
                    int expires = reply.optInt("expires_in_seconds", 600);
                    runOnUiThread(() -> {
                        createdPairingCode[0] = created;
                        pairingCode.setText(created);
                        codeCard.setVisibility(View.VISIBLE);
                        animateIn(codeCard, 0);
                        pairingExpiry.setText("الرمز صالح لمدة "
                                + Math.max(1, expires / 60) + " دقايق");
                        copyPairing.setVisibility(View.VISIBLE);
                        code.setText(created);
                        createPairing.setEnabled(true);
                        createPairing.setText("إنشاء رمز إقران جديد");
                        toast("الرمز جاهز، دوس اقرن التليفون");
                    });
                } catch (Exception e) {
                    runOnUiThread(() -> {
                        createPairing.setEnabled(true);
                        createPairing.setText("إنشاء رمز إقران");
                        toast("ما اتعملش الرمز: " + e.getMessage());
                    });
                }
            });
        });
        copyPairing.setOnClickListener(v -> {
            if (createdPairingCode[0].isEmpty()) return;
            ClipboardManager clipboard = (ClipboardManager)
                    getSystemService(Context.CLIPBOARD_SERVICE);
            if (clipboard != null) {
                clipboard.setPrimaryClip(ClipData.newPlainText(
                        "X AI pairing code", createdPairingCode[0]));
                toast("الرمز اتنسخ");
            }
        });
        Button pair = primaryButton("اقرن التليفون");
        pair.setOnClickListener(v -> {
            String c = code.getText().toString().trim();
            if (c.length() != 6) { toast("اكتب رمز الإقران 6 أرقام"); shake(code); return; }
            pair.setEnabled(false);
            pair.setText("بنقرن التليفون…");
            final String pairSession = Store.session(this);
            io(() -> {
                try {
                    if (!sessionStill(pairSession)) {
                        throw new IllegalStateException(
                                "اتغير الحساب، الإقران ما اتنفذش");
                    }
                    JSONObject body = new JSONObject().put("code", c)
                            .put("name", android.os.Build.MODEL);
                    JSONObject reply = Api.post(server(), "/api/phone/pair", body, "");
                    if (!sessionStill(pairSession)) {
                        throw new IllegalStateException(
                                "اتغير الحساب أثناء الإقران، التوكن ما اتحفظش");
                    }
                    Store.saveToken(this, reply.getString("device_token"));
                                        Store.setStopped(this, false);
                    Store.log(this, "التليفون اتقرن بنجاح");
                    runOnUiThread(() -> {
                        pair.setEnabled(true);
                        pair.setText("اقرن التليفون");
                        toast("اتقرن. فعّل إذن التحكم من الإعدادات.");
                        refreshSettings(status);
                    });
                } catch (Exception e) {
                    runOnUiThread(() -> {
                        pair.setEnabled(true);
                        pair.setText("اقرن التليفون");
                        toast("الإقران فشل: " + e.getMessage());
                    });
                }
            });
        });
        phone.addView(pair, match());
        Button permission = secondaryButton("فعّل إذن التحكم من إعدادات أندرويد");
        permission.setOnClickListener(v -> {
            externalActivityExpected = true;
            try {
                startActivity(new Intent(
                        Settings.ACTION_ACCESSIBILITY_SETTINGS));
            } catch (Exception e) {
                externalActivityExpected = false;
                toast("معرفناش نفتح إعدادات أندرويد.");
            }
        });
        phone.addView(permission, match());
        Button stop = Store.stopped(this)
                ? secondaryButton("▶ تشغيل تحكم التليفون تاني")
                : dangerButton("⛔ إيقاف فوري لتحكم التليفون");
        stop.setTextSize(17);
        stop.setOnClickListener(v ->
                setPhoneControlStopped(!Store.stopped(this),
                        this::showSettings));
        phone.addView(stop, match());
        phone.addView(text(Store.stopped(this)
                        ? "التحكم موقوف دلوقتي"
                                + (Store.stoppedAt(this) > 0
                                        ? " من " + new java.text.SimpleDateFormat(
                                                "HH:mm", Locale.US).format(
                                                new java.util.Date(
                                                        Store.stoppedAt(this)))
                                        : "")
                                + ". ولا أمر هيتنفذ لحد ما تشغّله بنفسك."
                        : "زرار الإيقاف بيوقف التنفيذ فورًا على التليفون "
                                + "وبيبلّغ السيرفر، حتى لو فيه أمر في الطريق.",
                13, Store.stopped(this) ? DANGER : MUTED, false), match());
        Button unpair = dangerButton("إلغاء الإقران");
        unpair.setOnClickListener(v -> confirmAction("إلغاء إقران التليفون؟",
                "توكن التحكم هيتمسح من التليفون والتحكم هيتوقف فورًا. "
                        + "هتحتاج رمز إقران جديد عشان ترجع تشغّله.",
                "أيوه، ألغي الإقران", () -> {
                    Store.setStopped(this, true);
                    final String unpairSession = Store.session(this);
                    io(() -> {
                        try {
                            Api.post(server(), "/api/phone/stop",
                                    new JSONObject().put("stopped", true),
                                    "Bearer " + unpairSession);
                        } catch (Exception ignored) {}
                        runOnUiThread(() -> {
                            Store.unpair(this);
                            toast("اتلغى الإقران والتحكم اتوقف");
                            showSettings();
                        });
                    });
                }));
        phone.addView(unpair, match());
        root.addView(phone, match());

        LinearLayout logCard = card();
        logCard.addView(sectionHeader("🧾", "سجل الإجراءات", ""));
        TextView logText = text(Store.logText(this), 13, MUTED, false);
        logText.setTypeface(Typeface.MONOSPACE);
        logCard.addView(logText);
        root.addView(logCard, match());

        Button back = secondaryButton("ارجع للشات");
        back.setOnClickListener(v -> showChat());
        root.addView(back, match());
        Button logout = dangerButton("تسجيل خروج");
        logout.setOnClickListener(v -> logout(logout));
        root.addView(logout, match());
        root.addView(bottomNav("settings"), match());
        TextView ownerFoot = text("X AI 7.10 · YE", 12, FAINT, true);
        ownerFoot.setGravity(Gravity.CENTER);
        root.addView(ownerFoot, match());

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        stagger(root);
        refreshSettings(status);
    }

    // --------------------------------------- «صوت X AI» (owner only)
    /**
     * Owner-only voice: only the project owner sees this card and can
     * record, change or delete the general X AI voice. The owner's
     * recorded voice becomes the X AI voice heard by every user in
     * live mode. Honest label: this approximates the owner's tone;
     * it is not guaranteed to be a full voice clone.
     * Server contract: POST /api/voice/sample (file + consent),
     * GET/DELETE /api/voice/profile, POST /api/voice/profile/use
     * {enabled}. /api/voice/speak applies the enabled profile from
     * the account token (use_personal_voice).
     */
    private String savedVoice() {
        return getSharedPreferences(VOICE_CHOICE_PREFS, MODE_PRIVATE)
                .getString("voice", "eg_male");
    }

    /** Canonical server voice name for a choice id. Catalog ids from
     *  /api/voice/options pass through unchanged. */
    private String voiceServerName(String id) {
        if (id != null && id.contains("Neural")) return id;
        if ("eg_male".equals(id)) return "ar-EG-ShakirNeural";
        if ("ar_male".equals(id)) return "ar-SA-HamedNeural";
        if ("ar_female".equals(id)) return "ar-SA-ZariyahNeural";
        return "ar-EG-SalmaNeural";
    }

    private String[][] voiceCatalogOptions;
    private boolean voiceCatalogExpanded;

    private void renderVoiceOptions(LinearLayout container,
                                    String[][] options) {
        container.removeAllViews();
        java.util.Map<String, Button> buttons = new java.util.HashMap<>();
        for (int i = 0; i < options.length; i += 2) {
            LinearLayout pair = row(Gravity.CENTER);
            for (int k = i; k < Math.min(i + 2, options.length); k++) {
                String id = options[k][0];
                Button option = secondaryButton(options[k][1]);
                option.setTextSize(14);
                option.setMinHeight(dp(58));
                option.setOnClickListener(v -> {
                    draftVoice = id;
                    for (java.util.Map.Entry<String, Button> entry
                            : buttons.entrySet()) {
                        styleVoiceOption(entry.getValue(),
                                entry.getKey().equals(draftVoice)
                                        || voiceServerName(entry.getKey())
                                                .equals(voiceServerName(draftVoice)));
                    }
                });
                buttons.put(id, option);
                LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0,
                        LinearLayout.LayoutParams.WRAP_CONTENT, 1);
                params.setMargins(dp(4), dp(4), dp(4), dp(4));
                pair.addView(option, params);
            }
            container.addView(pair, match());
        }
        for (java.util.Map.Entry<String, Button> entry : buttons.entrySet()) {
            styleVoiceOption(entry.getValue(),
                    entry.getKey().equals(draftVoice)
                            || voiceServerName(entry.getKey())
                                    .equals(voiceServerName(draftVoice)));
        }
    }

    private float savedFloat(String key, float fallback) {
        return getSharedPreferences(VOICE_CHOICE_PREFS, MODE_PRIVATE)
                .getInt(key, Math.round(fallback * 100)) / 100f;
    }

    private float effectiveSpeed() {
        return previewingDraft ? draftSpeed : savedFloat("speed", 1.24f);
    }

    private float effectivePitch() {
        return previewingDraft ? draftPitch : savedFloat("pitch", 1.23f);
    }

    private int effectiveEnergy() {
        return previewingDraft ? draftEnergy
                : getSharedPreferences(VOICE_CHOICE_PREFS, MODE_PRIVATE)
                        .getInt("energy", 70);
    }

    /**
     * User voice choice: Egyptian/Arabic man/woman, speed, pitch and
     * energy sliders, a preview that speaks with the draft settings
     * before choosing, and an explicit save. Recording/changing the
     * general voice itself stays owner-only (card below, owner only);
     * the owner voice option comes later for the owner only.
     */
    private LinearLayout voiceChoiceCard() {
        SharedPreferences prefs =
                getSharedPreferences(VOICE_CHOICE_PREFS, MODE_PRIVATE);
        draftVoice = prefs.getString("voice", "eg_male");
        draftSpeed = savedFloat("speed", 1.24f);
        draftPitch = savedFloat("pitch", 1.23f);
        draftEnergy = prefs.getInt("energy", 70);
        voiceSliders.clear();

        LinearLayout card = card();
        card.addView(sectionHeader("🔊", "صوت X AI",
                "اختار الصوت اللي يعجبك: مصري أو عربي، رجل أو ست، "
                + "وظبط السرعة والنبرة والطاقة، اسمع معاينة الأول، "
                + "وبعدين احفظ اختيارك. تسجيل أو تغيير الصوت العام "
                + "نفسه للمالك فقط، والافتراضي صوت شاكر مضبوط على نبرة المالك تقريبًا، مش استنساخ."));

        String[][] options = {
                {"eg_male", "🇪🇬 مصري رجل\nشاكر"},
                {"eg_female", "🇪🇬 مصري ست\nسلمى"},
                {"ar_male", "🌍 عربي رجل\nحامد"},
                {"ar_female", "🌍 عربي ست\nزارية"},
        };
        LinearLayout optionsBox = column();
        renderVoiceOptions(optionsBox, options);
        card.addView(optionsBox, match());
        Button allVoices = secondaryButton("كل الأصوات العربية…");
        allVoices.setOnClickListener(v -> {
            if (voiceCatalogOptions == null) {
                toast("لسه بنجيب كتالوج الأصوات من السيرفر…");
                return;
            }
            voiceCatalogExpanded = !voiceCatalogExpanded;
            renderVoiceOptions(optionsBox, voiceCatalogExpanded
                    ? voiceCatalogOptions : options);
            allVoices.setText(voiceCatalogExpanded
                    ? "أصوات أقل" : "كل الأصوات العربية ("
                            + voiceCatalogOptions.length + " صوت)");
        });
        card.addView(allVoices, match());
        // Full catalog from the server (Egyptian first, man/woman);
        // the four above stay as the offline fallback.
        final String catalogSession = Store.session(this);
        io(() -> {
            try {
                JSONObject reply = Api.get(server(), "/api/voice/options",
                        "Bearer " + catalogSession);
                if (!sessionStill(catalogSession)) return;
                JSONArray voices = reply.optJSONArray("voices");
                if (voices == null || voices.length() == 0) return;
                String[][] catalog = new String[voices.length()][2];
                for (int i = 0; i < voices.length(); i++) {
                    JSONObject voice = voices.optJSONObject(i);
                    if (voice == null) continue;
                    catalog[i][0] = voice.optString("id");
                    catalog[i][1] = (voice.optBoolean("egyptian")
                            ? "🇪🇬 " : "🌍 ")
                            + voice.optString("name") + " — "
                            + voice.optString("gender_ar") + "\n"
                            + voice.optString("dialect");
                }
                runOnUiThread(() -> {
                    voiceCatalogOptions = catalog;
                    allVoices.setText("كل الأصوات العربية ("
                            + catalog.length + " صوت)");
                });
            } catch (Exception ignored) {
                // Offline: the Egyptian/Arabic four above still work.
            }
        });

        TextView speedValue = pill("", GREEN, GREEN_SOFT);
        card.addView(sliderRow("السرعة", speedValue,
                Math.round((draftSpeed - 0.75f) * 200), progress -> {
                    draftSpeed = 0.75f + progress / 200f;
                    speedValue.setText(String.format(Locale.US,
                            "%.2fx", draftSpeed));
                }), match());
        speedValue.setText(String.format(Locale.US, "%.2fx", draftSpeed));

        TextView pitchValue = pill("", GREEN, GREEN_SOFT);
        card.addView(sliderRow("النبرة (أعمق ↔ أرفع)", pitchValue,
                Math.round((draftPitch - 0.85f) / 0.003f), progress -> {
                    draftPitch = 0.85f + progress * 0.003f;
                    pitchValue.setText(String.format(Locale.US,
                            "%.2fx", draftPitch));
                }), match());
        pitchValue.setText(String.format(Locale.US, "%.2fx", draftPitch));

        TextView energyValue = pill("", GREEN, GREEN_SOFT);
        card.addView(sliderRow("الطاقة (هادية ↔ حماسية)", energyValue,
                draftEnergy, progress -> {
                    draftEnergy = progress;
                    energyValue.setText(draftEnergy + "%");
                }), match());
        energyValue.setText(draftEnergy + "%");

        // Presets mirror VOICE_PRESETS in app/voice.py.
        String[][] presets = {
                {"طبيعي", "0", "0", "50"}, {"قوي", "5", "5", "85"},
                {"حماسي", "15", "10", "100"}, {"هادي", "-10", "-5", "35"},
                {"عميق", "-5", "-20", "70"}, {"واضح", "-5", "0", "65"},
        };
        for (int i = 0; i < presets.length; i += 3) {
            LinearLayout presetRow = row(Gravity.CENTER);
            for (int k = i; k < Math.min(i + 3, presets.length); k++) {
                String[] preset = presets[k];
                Button chip = secondaryButton(preset[0]);
                chip.setTextSize(14);
                chip.setOnClickListener(v -> {
                    if (voiceSliders.size() < 3) return;
                    float speed = 1f + Integer.parseInt(preset[1]) / 100f;
                    float pitch = 1f + Integer.parseInt(preset[2]) / 122f;
                    voiceSliders.get(0).setProgress(
                            Math.round((speed - 0.75f) * 200));
                    voiceSliders.get(1).setProgress(
                            Math.round((pitch - 0.85f) / 0.003f));
                    voiceSliders.get(2).setProgress(
                            Integer.parseInt(preset[3]));
                    toast("بريست «" + preset[0] + "» — اسمع معاينة واحفظ");
                });
                LinearLayout.LayoutParams chipParams =
                        new LinearLayout.LayoutParams(0,
                                LinearLayout.LayoutParams.WRAP_CONTENT, 1);
                chipParams.setMargins(dp(4), dp(4), dp(4), dp(4));
                presetRow.addView(chip, chipParams);
            }
            card.addView(presetRow, match());
        }

        TextView status = text("اختيارك الحالي محفوظ على تليفونك "
                + "وهيشتغل في اللايف على طول.", 13, MUTED, false);
        LinearLayout actions = row(Gravity.CENTER);
        Button preview = secondaryButton("▶ اسمع معاينة");
        preview.setOnClickListener(v -> {
            muted = false;
            previewingDraft = true;
            status.setText("بتسمع المعاينة بالإعدادات اللي اخترتها… "
                    + "لو عجبك دوس «حفظ اختياري».");
            speak("أهلًا بيك في إكس ايه آي، ده الصوت اللي اخترته. "
                    + "لو عجبك دوس حفظ اختياري.", false,
                    () -> status.setText("خلصت المعاينة. دوس «حفظ اختياري» "
                            + "عشان الصوت ده يبقى صوتك في اللايف."));
        });
        actions.addView(preview, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        actions.addView(spacer(dp(10)));
        Button save = primaryButton("حفظ اختياري");
        save.setOnClickListener(v -> {
            getSharedPreferences(VOICE_CHOICE_PREFS, MODE_PRIVATE).edit()
                    .putString("voice", draftVoice)
                    .putInt("speed", Math.round(draftSpeed * 100))
                    .putInt("pitch", Math.round(draftPitch * 100))
                    .putInt("energy", draftEnergy)
                    .apply();
            status.setText("اتحفظ اختيارك ✓ هيشتغل في اللايف من دلوقتي.");
            toast("اتحفظ اختيار الصوت");
            voicePrewarmed = false;
            // Also save on the account, so web/other devices match.
            // This changes only your playback, never the owner voice.
            final String voiceSaveSession = Store.session(this);
            final String voiceSaveVoice = draftVoice;
            final float voiceSaveSpeed = draftSpeed;
            final float voiceSavePitch = draftPitch;
            final int voiceSaveEnergy = draftEnergy;
            io(() -> {
                try {
                    if (!sessionStill(voiceSaveSession)) return;
                    JSONObject body = new JSONObject()
                            .put("voice", voiceServerName(voiceSaveVoice))
                            .put("rate_percent",
                                    Math.round((voiceSaveSpeed - 1f) * 100f))
                            .put("pitch_hz",
                                    Math.round((voiceSavePitch - 1f) * 122f))
                            .put("energy", voiceSaveEnergy);
                    Api.post(server(), "/api/voice/settings", body,
                            "Bearer " + voiceSaveSession);
                    runOnUiThread(() -> status.setText(
                            "اتحفظ اختيارك على حسابك ✓ هيشتغل في اللايف "
                                    + "والويب من دلوقتي."));
                } catch (Exception ignored) {
                    // Local choice already saved; account sync retries
                    // next time the user saves.
                }
            });
        });
        actions.addView(save, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        card.addView(actions, match());
        card.addView(status, match());
        return card;
    }

    private void styleVoiceOption(Button button, boolean selected) {
        button.setTextColor(WHITE);
        button.setBackground(selected
                ? gradient(new int[]{LIME_LIGHT, GREEN},
                        GradientDrawable.Orientation.TL_BR, dp(19), 0, 0)
                : pressable(new int[]{Color.TRANSPARENT, Color.TRANSPARENT},
                        new int[]{SURFACE, SURFACE}, dp(999), 0));
        button.setElevation(0);
    }

    private interface SliderChange { void onChange(int progress); }

    /** Label + value pill + blue slider (0..100). */
    private LinearLayout sliderRow(String label, TextView valuePill,
                                   int initial, SliderChange change) {
        LinearLayout box = column();
        LinearLayout head = row(Gravity.CENTER_VERTICAL);
        TextView title = text(label, 15, WHITE, true);
        title.setPadding(0, dp(6), 0, dp(2));
        head.addView(title, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        head.addView(valuePill);
        box.addView(head, match());
        SeekBar slider = new SeekBar(this);
        voiceSliders.add(slider);
        slider.setMax(100);
        slider.setProgress(Math.max(0, Math.min(100, initial)));
        slider.setProgressTintList(ColorStateList.valueOf(GREEN));
        slider.setThumbTintList(ColorStateList.valueOf(LIME_LIGHT));
        slider.setProgressBackgroundTintList(ColorStateList.valueOf(CARD2));
        slider.setPadding(dp(8), dp(10), dp(8), dp(10));
        slider.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar bar,
                    int progress, boolean fromUser) {
                change.onChange(progress);
            }
            @Override public void onStartTrackingTouch(SeekBar bar) {}
            @Override public void onStopTrackingTouch(SeekBar bar) {}
        });
        box.addView(slider, match());
        return box;
    }

    /** Show the owner voice section only to the owner; remove it
     *  entirely for everyone else (no record/change/delete UI). */
    private void refreshOwnerVoiceSlot(boolean owner) {
        if (ownerVoiceSlot == null) return;
        if (!owner) {
            ownerVoiceSlot.removeAllViews();
            ownerVoiceSlot.setVisibility(View.GONE);
            return;
        }
        ownerVoiceSlot.setVisibility(View.VISIBLE);
        if (ownerVoiceSlot.getChildCount() == 0) {
            ownerVoiceSlot.addView(voiceProfileCard(), match());
        }
    }

    private LinearLayout voiceProfileCard() {
        SharedPreferences prefs = getSharedPreferences(VOICE_PREFS, MODE_PRIVATE);
        profileHasVoice = prefs.getBoolean("has_voice", false);
        profileUseMine = prefs.getBoolean("use_my_voice", false);
        profileDeleteArmed = false;

        LinearLayout card = card();
        LinearLayout head = row(Gravity.CENTER_VERTICAL);
        LinearLayout headText = column();
        headText.addView(sectionHeader("👑", "صوت X AI — للمالك فقط",
                "انت المالك: صوتك اللي تسجله هنا هو صوت X AI اللي كل المستخدمين هيسمعوه في اللايف. المستخدم العادي ما يشوفش القسم ده ولا يقدر يسجل أو يبدل أو يحذف الصوت."));
        head.addView(headText, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        profileStatePill = pill("", MUTED, CARD2);
        head.addView(profileStatePill);
        card.addView(head, match());

        LinearLayout promptCard = column();
        promptCard.setPadding(dp(4), dp(12), dp(4), dp(12));
        promptCard.setBackgroundColor(Color.TRANSPARENT);
        TextView promptLabel = text("اقرا الجملة دي بصوتك الطبيعي:", 13, GREEN, true);
        promptLabel.setPadding(0, 0, 0, dp(4));
        promptCard.addView(promptLabel);
        TextView prompt = text("«" + VOICE_PROMPT + "»", 17, WHITE, true);
        prompt.setLineSpacing(dp(4), 1.2f);
        promptCard.addView(prompt);
        card.addView(promptCard, match());

        profileConsent = new CheckBox(this);
        profileConsent.setText("أوافق كمالك إن X AI يحفظ عينة صوتي ويستخدمها "
                + "كصوت X AI العام لكل المستخدمين في اللايف. أقدر أبدلها "
                + "أو أحذفها في أي وقت من هنا، ومحدش غيري يقدر يغيرها.");
        profileConsent.setTextColor(WHITE);
        profileConsent.setTextSize(14);
        profileConsent.setButtonTintList(ColorStateList.valueOf(GREEN));
        profileConsent.setPadding(dp(6), dp(8), dp(6), dp(8));
        card.addView(profileConsent, match());

        profileRecordButton = primaryButton("⏺ سجل صوت X AI");
        profileRecordButton.setOnClickListener(v -> {
            if (profileRecording) stopProfileRecordingAndUpload();
            else if (!profileConsent.isChecked()) {
                setProfileStatus("لازم توافق الأول على استخدام صوتك كصوت X AI العام، "
                        + "علّم على خانة الموافقة وبعدين سجل.");
                shake(profileConsent);
            } else {
                ensureMicPermission("profile");
            }
        });
        card.addView(profileRecordButton, match());

        LinearLayout sampleRow = row(Gravity.CENTER);
        profileSampleButton = secondaryButton("▶ شغل عينة");
        profileSampleButton.setOnClickListener(v -> playVoiceSample());
        sampleRow.addView(profileSampleButton, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        sampleRow.addView(spacer(dp(10)));
        profileDeleteButton = dangerButton("🗑 حذف صوت X AI");
        profileDeleteButton.setOnClickListener(v -> deleteVoiceProfile());
        sampleRow.addView(profileDeleteButton, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        card.addView(sampleRow, match());

        LinearLayout useRow = row(Gravity.CENTER_VERTICAL);
        useRow.setPadding(dp(4), dp(8), dp(4), dp(8));
        LinearLayout useText = column();
        TextView useTitle = text("فعّل صوت المالك للكل", 16, WHITE, true);
        useTitle.setPadding(0, 0, 0, 0);
        useText.addView(useTitle);
        TextView useSub = text("لما يكون شغال، كل المستخدمين هيسمعوا رد اللايف بنبرة قريبة من صوتك.",
                13, MUTED, false);
        useSub.setPadding(0, 0, 0, 0);
        useText.addView(useSub);
        useRow.addView(useText, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        profileUseSwitch = new Switch(this);
        profileUseSwitch.setChecked(profileUseMine && profileHasVoice);
        profileUseSwitch.setThumbTintList(ColorStateList.valueOf(WHITE));
        profileUseSwitch.setTrackTintList(ColorStateList.valueOf(GREEN_DARK));
        profileUseSwitch.setOnCheckedChangeListener((button, checked) -> {
            if (checked && !profileHasVoice) {
                profileUseSwitch.setChecked(false);
                setProfileStatus("سجل صوتك وارفعه الأول، وبعدين فعّل «فعّل صوت المالك للكل».");
                return;
            }
            setUseMyVoice(checked);
        });
        useRow.addView(profileUseSwitch);
        card.addView(useRow, match());

        profileStatus = text("", 14, MUTED, false);
        profileStatus.setAccessibilityLiveRegion(
                View.ACCESSIBILITY_LIVE_REGION_POLITE);
        card.addView(profileStatus, match());
        card.addView(text("تصريح صريح: ده تقريب لنبرة صوتك، ومش بالضرورة "
                + "استنساخ كامل يطابق صوتك 100%. العينة دي هي صوت X AI "
                + "العام لكل المستخدمين، ومحدش غيرك كمالك يقدر يبدلها أو "
                + "يحذفها، وحذفها من هنا بيمسحها من السيرفر.",
                13, MUTED, false));
        refreshVoiceProfileUi();
        fetchVoiceProfile();
        return card;
    }

    private void setProfileStatus(String value) {
        if (profileStatus != null) profileStatus.setText(value);
    }

    private void saveVoicePrefs() {
        getSharedPreferences(VOICE_PREFS, MODE_PRIVATE).edit()
                .putBoolean("has_voice", profileHasVoice)
                .putBoolean("use_my_voice", profileUseMine)
                .apply();
    }

    private void refreshVoiceProfileUi() {
        if (profileStatePill != null) {
            if (profileHasVoice && profileUseMine) {
                stylePill(profileStatePill, "● صوت المالك شغال للكل", GREEN, GREEN_SOFT);
            } else if (profileHasVoice) {
                stylePill(profileStatePill, "محفوظ", WHITE, CARD2);
            } else {
                stylePill(profileStatePill, "مش مسجل", MUTED, CARD2);
            }
        }
        if (profileUseSwitch != null) {
            boolean wanted = profileUseMine && profileHasVoice;
            if (profileUseSwitch.isChecked() != wanted) {
                // Avoid re-firing the listener for a programmatic sync.
                profileUseSwitch.setOnCheckedChangeListener(null);
                profileUseSwitch.setChecked(wanted);
                profileUseSwitch.setOnCheckedChangeListener((button, checked) -> {
                    if (checked && !profileHasVoice) {
                        profileUseSwitch.setChecked(false);
                        setProfileStatus("سجل صوتك وارفعه الأول، وبعدين فعّل «فعّل صوت المالك للكل».");
                        return;
                    }
                    setUseMyVoice(checked);
                });
            }
        }
        if (profileDeleteButton != null) {
            profileDeleteButton.setEnabled(profileHasVoice);
            profileDeleteButton.setAlpha(profileHasVoice ? 1f : 0.45f);
        }
    }

    private void fetchVoiceProfile() {
        final String profileSession = Store.session(this);
        io(() -> {
            try {
                JSONObject reply = Api.get(server(), "/api/voice/profile",
                        "Bearer " + profileSession);
                if (!sessionStill(profileSession)) return;
                runOnUiThread(() -> {
                    if (!sessionStill(profileSession)) return;
                    profileHasVoice = reply.optBoolean("exists",
                            reply.optBoolean("has_voice", profileHasVoice));
                    profileUseMine = reply.optBoolean("enabled",
                            reply.optBoolean("use_my_voice", profileUseMine));
                    saveVoicePrefs();
                    refreshVoiceProfileUi();
                    if (profileHasVoice) {
                        setProfileStatus(profileUseMine
                                ? "صوتك محفوظ وهو صوت X AI الشغال لكل المستخدمين في اللايف."
                                : "صوتك محفوظ. فعّل «فعّل صوت المالك للكل» عشان يبقى صوت X AI لكل المستخدمين.");
                    }
                });
            } catch (Exception ignored) {
                // Endpoint may not be live yet; local state stays honest.
            }
        });
    }

    private void startProfileRecording() {
        if (profileRecording) return;
        stopSpeech();
        try {
            profileRecordFile = new File(getFilesDir(), "my-voice-sample.m4a");
            profileRecorder = Build.VERSION.SDK_INT >= 31
                    ? new MediaRecorder(this) : new MediaRecorder();
            profileRecorder.setAudioSource(MediaRecorder.AudioSource.MIC);
            profileRecorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            profileRecorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
            profileRecorder.setAudioSamplingRate(32000);
            profileRecorder.setAudioEncodingBitRate(64000);
            profileRecorder.setOutputFile(profileRecordFile.getAbsolutePath());
            profileRecorder.prepare();
            profileRecorder.start();
            profileRecording = true;
            final int profileGen = ++profileRecordGeneration;
            if (profileRecordButton != null) {
                profileRecordButton.setText("⏹ وقف وارفع صوت X AI");
            }
            setProfileStatus("بسجل… اقرا الجملة على مهلك بصوتك الطبيعي "
                    + "(حوالي 15 ل 30 ثانية)، وبعدين دوس «وقف وارفع صوت X AI».");
            uiHandler.postDelayed(() -> {
                if (profileRecording
                        && profileGen == profileRecordGeneration) {
                    stopProfileRecordingAndUpload();
                }
            }, 35000);
        } catch (Exception e) {
            profileRecording = false;
            releaseProfileRecorder();
            setProfileStatus("معرفناش نبدأ التسجيل: " + e.getMessage());
        }
    }

    private void releaseProfileRecorder() {
        if (profileRecorder != null) {
            try { profileRecorder.release(); } catch (Exception ignored) {}
            profileRecorder = null;
        }
    }

    private void stopProfileRecordingAndUpload() {
        if (!profileRecording || profileRecorder == null) return;
        profileRecordGeneration++;
        try {
            profileRecorder.stop();
        } catch (Exception e) {
            profileRecording = false;
            releaseProfileRecorder();
            if (profileRecordButton != null) {
                profileRecordButton.setText("⏺ سجل صوت X AI");
            }
            setProfileStatus("التسجيل كان قصير أو فاضي. اقرا الجملة كلها وحاول تاني.");
            return;
        }
        profileRecording = false;
        releaseProfileRecorder();
        if (profileRecordButton != null) {
            profileRecordButton.setText("⏺ سجل صوت X AI من جديد");
            profileRecordButton.setEnabled(false);
        }
        if (profileRecordFile == null || !profileRecordFile.isFile()
                || profileRecordFile.length() == 0) {
            if (profileRecordButton != null) profileRecordButton.setEnabled(true);
            setProfileStatus("التسجيل طلع فاضي. حاول تسجل تاني.");
            return;
        }
        setProfileStatus("برفع عينة صوتك للسيرفر عشان تبقى صوت X AI للكل…");
        final String uploadProfileSession = Store.session(this);
        final File uploadProfileFile = profileRecordFile;
        io(() -> {
            try {
                if (!sessionStill(uploadProfileSession)) {
                    throw new IllegalStateException(
                            "اتغير الحساب، العينة ما اترفعتش");
                }
                JSONObject reply = uploadVoiceProfile(
                        uploadProfileFile, uploadProfileSession);
                runOnUiThread(() -> {
                    if (!sessionStill(uploadProfileSession)) return;
                    profileHasVoice = true;
                    JSONObject profile = reply.optJSONObject("profile");
                    profileUseMine = profile == null
                            || profile.optBoolean("enabled", true);
                    saveVoicePrefs();
                    refreshVoiceProfileUi();
                    if (profileRecordButton != null) {
                        profileRecordButton.setEnabled(true);
                    }
                    setProfileStatus("تمام، صوتك اتحفظ وبقى صوت X AI لكل المستخدمين. "
                            + "ده تقريب لنبرتك، جرّب «شغل عينة» أو افتح اللايف.");
                    toast("صوتك بقى صوت X AI للكل");
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (profileRecordButton != null) {
                        profileRecordButton.setEnabled(true);
                    }
                    setProfileStatus("العينة اتسجلت على تليفونك وتقدر تسمعها "
                            + "بـ«شغل عينة»، بس الرفع للسيرفر ما نفعش: "
                            + e.getMessage());
                });
            }
        });
    }

    /** Multipart POST /api/voice/sample: file + consent + prompt,
     *  size/type validated and response-capped by Api. */
    private JSONObject uploadVoiceProfile(File file, String session)
            throws Exception {
        if (file == null || !file.isFile() || file.length() < 1024) {
            throw new IllegalStateException("عينة الصوت قصيرة أو فاضية");
        }
        if (file.length() > Api.MAX_VOICE_SAMPLE_BYTES) {
            throw new IllegalStateException("عينة الصوت أكبر من 10MB");
        }
        java.util.Map<String, String> fields = new java.util.LinkedHashMap<>();
        fields.put("consent", "true");
        fields.put("prompt", VOICE_PROMPT);
        return Api.uploadMultipart(server(), "/api/voice/sample", file,
                "audio/mp4", "Bearer " + session, fields,
                Api.MAX_VOICE_SAMPLE_BYTES);
    }

    private void setUseMyVoice(boolean enabled) {
        profileUseMine = enabled;
        saveVoicePrefs();
        refreshVoiceProfileUi();
        setProfileStatus(enabled
                ? "بنفعّل صوتك كصوت X AI لكل المستخدمين…"
                : "بنوقف صوت المالك، واللايف هيرجع للصوت الأساسي…");
        final String useVoiceSession = Store.session(this);
        io(() -> {
            try {
                if (!sessionStill(useVoiceSession)) {
                    throw new IllegalStateException("اتغير الحساب");
                }
                JSONObject body = new JSONObject().put("enabled", enabled);
                Api.post(server(), "/api/voice/profile/use", body,
                        "Bearer " + useVoiceSession);
                runOnUiThread(() -> {
                    if (!sessionStill(useVoiceSession)) return;
                    refreshVoiceProfileUi();
                    setProfileStatus(enabled
                            ? "تمام، كل المستخدمين هيسمعوا اللايف بنبرة قريبة من صوتك."
                            : "تمام، اللايف هيرجع لصوت X AI الأساسي لكل المستخدمين. "
                              + "عينتك لسه محفوظة لحد ما تحذفها.");
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    profileUseMine = !enabled;
                    saveVoicePrefs();
                    refreshVoiceProfileUi();
                    setProfileStatus("ما نفعش نغيّر الإعداد على السيرفر: "
                            + e.getMessage());
                });
            }
        });
    }

    private void playVoiceSample() {
        stopSpeech();
        File local = profileRecordFile != null ? profileRecordFile
                : new File(getFilesDir(), "my-voice-sample.m4a");
        if (!(profileHasVoice && profileUseMine)
                && local.isFile() && local.length() > 0) {
            setProfileStatus("دي عينة صوتك اللي سجلتها على تليفونك قبل ما تترفع.");
            playLocalFile(local);
            return;
        }
        if (!profileHasVoice) {
            setProfileStatus("لسه مفيش عينة. سجل صوتك الأول وبعدين شغل العينة.");
            return;
        }
        setProfileStatus("بجيب عينة بصوت X AI من السيرفر…");
        speak("أهلًا، أنا إكس ايه آي. ده صوت المالك، وهو صوتي اللي كل المستخدمين هيسمعوه.",
                false, () -> setProfileStatus(
                        "دي عينة النبرة القريبة من صوتك من السيرفر."));
    }

    private void playLocalFile(File file) {
        releasePlayer();
        try {
            player = new MediaPlayer();
            player.setAudioAttributes(new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build());
            player.setDataSource(file.getAbsolutePath());
            player.setOnCompletionListener(mp -> releasePlayer());
            player.setOnErrorListener((mp, what, extra) -> {
                setProfileStatus("معرفناش نشغل العينة على الجهاز.");
                return true;
            });
            final MediaPlayer samplePlayer = player;
            player.setOnPreparedListener(mp -> {
                if (samplePlayer == player) {
                    try { mp.start(); } catch (Exception ignored) {}
                }
            });
            player.prepareAsync();
        } catch (Exception e) {
            setProfileStatus("معرفناش نشغل العينة: " + e.getMessage());
        }
    }

    private void deleteVoiceProfile() {
        if (!profileHasVoice) return;
        if (!profileDeleteArmed) {
            profileDeleteArmed = true;
            if (profileDeleteButton != null) {
                profileDeleteButton.setText("متأكد؟ دوس تاني للحذف");
            }
            setProfileStatus("الحذف هيمسح صوت X AI العام من السيرفر "
                    + "ومن تليفونك. دوس «حذف صوت X AI» تاني للتأكيد.");
            final int deleteGen = ++profileDeleteGeneration;
            uiHandler.postDelayed(() -> {
                if (deleteGen != profileDeleteGeneration) return;
                profileDeleteArmed = false;
                if (profileDeleteButton != null) {
                    profileDeleteButton.setText("🗑 حذف صوت X AI");
                }
            }, 6000);
            return;
        }
        profileDeleteArmed = false;
        if (profileDeleteButton != null) {
            profileDeleteButton.setText("🗑 حذف صوت X AI");
            profileDeleteButton.setEnabled(false);
        }
        setProfileStatus("بنحذف صوت X AI العام من السيرفر…");
        final String deleteProfileSession = Store.session(this);
        io(() -> {
            try {
                if (!sessionStill(deleteProfileSession)) {
                    throw new IllegalStateException(
                            "اتغير الحساب، الحذف ما اتنفذش");
                }
                Api.delete(server(), "/api/voice/profile",
                        "Bearer " + deleteProfileSession);
                runOnUiThread(() -> {
                    if (!sessionStill(deleteProfileSession)) return;
                    profileHasVoice = false;
                    profileUseMine = false;
                    saveVoicePrefs();
                    File local = new File(getFilesDir(), "my-voice-sample.m4a");
                    if (local.exists()) local.delete();
                    profileRecordFile = null;
                    refreshVoiceProfileUi();
                    setProfileStatus("اتحذف صوتك من السيرفر ومن تليفونك. "
                            + "اللايف هيرجع لصوت X AI الأساسي.");
                    toast("اتحذف صوت X AI العام");
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    refreshVoiceProfileUi();
                    setProfileStatus("الحذف ما نفعش على السيرفر: "
                            + e.getMessage() + ". صوتك لسه محفوظ لحد ما الحذف ينجح.");
                });
            }
        });
    }

    // ------------------------------------------- confirmations + endpoint
    /** One explicit confirmation before any consequential action. */
    private void confirmAction(String title, String message,
                               String positive, Runnable action) {
        new AlertDialog.Builder(this)
                .setTitle(title)
                .setMessage(message)
                .setPositiveButton(positive, (dialog, which) -> action.run())
                .setNegativeButton("إلغاء", null)
                .show();
    }

    private String truncate(String value, int max) {
        String text = value == null ? "" : value.trim();
        return text.length() <= max ? text
                : text.substring(0, max) + "…";
    }

    /**
     * Server endpoint card: shows the effective HTTPS endpoint and where
     * it came from (saved on this phone vs injected at build time),
     * tests a candidate against /api/health without saving it, and
     * saves only validated HTTPS. Changing endpoint while signed in
     * signs out + unpairs first, because the old session/device token
     * belong to the old server.
     */
    private LinearLayout endpointCard(boolean welcome) {
        LinearLayout card = card();
        String effective = server();
        String source = !Store.savedServer(this).isEmpty()
                ? "محفوظ على التليفون"
                : (!Store.injectedServer().isEmpty()
                        ? "افتراضي الإنتاج من نسخة التطبيق"
                        : "لسه مش متظبط");
        card.addView(sectionHeader("🌐", "رابط السيرفر",
                effective.isEmpty()
                        ? "اكتب رابط السيرفر بصيغة https://… عشان التطبيق يقدر يتصل."
                        : "المتصل بيه دلوقتي: " + effective + " (" + source + "). "
                                + "تقدر تختبر رابط تاني أو تغيّره، ولازم يكون HTTPS."));
        EditText field = input("https://…",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        field.setText(effective);
        field.setSingleLine(true);
        card.addView(field, match());
        TextView status = text("", 13, MUTED, false);
        status.setAccessibilityLiveRegion(
                View.ACCESSIBILITY_LIVE_REGION_POLITE);
        LinearLayout actions = row(Gravity.CENTER);
        Button test = secondaryButton("اختبار الاتصال");
        test.setOnClickListener(v -> {
            String candidate;
            try {
                candidate = Api.validateServer(field.getText().toString());
            } catch (Exception e) {
                status.setText(e.getMessage());
                shake(field);
                return;
            }
            test.setEnabled(false);
            status.setText("بنختبر " + candidate + " …");
            io(() -> {
                try {
                    JSONObject health = Api.get(candidate, "/api/health", "");
                    runOnUiThread(() -> {
                        test.setEnabled(true);
                        status.setText("الاتصال شغال ✓ السيرفر رد: "
                                + truncate(health.toString(), 120));
                    });
                } catch (Exception e) {
                    runOnUiThread(() -> {
                        test.setEnabled(true);
                        status.setText("الاتصال ما نفعش: " + e.getMessage());
                    });
                }
            });
        });
        actions.addView(test, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        actions.addView(spacer(dp(8)));
        Button save = primaryButton("حفظ الرابط");
        save.setOnClickListener(v -> {
            String candidate;
            try {
                candidate = Api.validateServer(field.getText().toString());
            } catch (Exception e) {
                status.setText(e.getMessage());
                shake(field);
                return;
            }
            if (candidate.equals(server())) {
                toast("ده نفس رابط السيرفر الحالي");
                return;
            }
            if (!Store.session(this).isEmpty()) {
                confirmAction("تغيير رابط السيرفر؟",
                        "هتتسجل خروجك من السيرفر الحالي وهيتلغي إقران "
                                + "التليفون، لأن الجلسة والتوكن بتوع السيرفر القديم. "
                                + "المحادثات المحفوظة على السيرفر القديم مش هتظهر "
                                + "على الجديد.",
                        "أيوه، غيّر وسجل خروجي",
                        () -> applyEndpointChange(candidate));
            } else {
                Store.setServer(this, candidate);
                toast("اتحفظ رابط السيرفر");
                if (welcome) showWelcome(); else showSettings();
            }
        });
        actions.addView(save, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        card.addView(actions, match());
        if (!Store.savedServer(this).isEmpty()
                && !Store.injectedServer().isEmpty()) {
            Button reset = secondaryButton("ارجع لرابط الإنتاج الافتراضي");
            reset.setOnClickListener(v -> {
                if (Store.injectedServer().equals(server())) {
                    toast("انت أصلًا على الافتراضي");
                    return;
                }
                if (!Store.session(this).isEmpty()) {
                    confirmAction("الرجوع للرابط الافتراضي؟",
                            "هتتسجل خروجك وهيتلغي إقران التليفون، وبعدها "
                                    + "سجل دخولك على سيرفر الإنتاج.",
                            "أيوه، ارجع وسجل خروجي",
                            () -> applyEndpointChange(null));
                } else {
                    Store.clearServer(this);
                    toast("رجعنا لرابط الإنتاج الافتراضي");
                    if (welcome) showWelcome(); else showSettings();
                }
            });
            card.addView(reset, match());
        }
        card.addView(status, match());
        return card;
    }

    /** Switch endpoint: stop control on the old server, wipe local
     *  session/pairing/cache, then save (or clear to the default). */
    private void applyEndpointChange(String candidateOrNull) {
        final String oldServer = server();
        final String session = Store.session(this);
        io(() -> {
            try {
                if (!oldServer.isEmpty() && !session.isEmpty()) {
                    Api.post(oldServer, "/api/phone/stop",
                            new JSONObject().put("stopped", true),
                            "Bearer " + session);
                }
            } catch (Exception ignored) {}
            runOnUiThread(() -> {
                chatGeneration++;
                sending = false;
                if (activeStream != null) {
                    activeStream.cancel();
                    activeStream = null;
                }
                stopVoice();
                stopSpeech();
                WakeWordService.stop(this);
                Store.setWakeWordEnabled(this, false);
                Store.unpair(this);
                Store.clearSession(this);
                OfflineCache.clear(this);
                if (candidateOrNull == null) Store.clearServer(this);
                else Store.setServer(this, candidateOrNull);
                backStack.clear();
                toast("اتغيّر رابط السيرفر. سجل دخولك من جديد.");
                showWelcome();
            });
        });
    }

    /**
     * Immediate phone-control stop/start. Stopping is local-first and
     * instant (persisted with commit, checked between command steps),
     * then mirrored to the server kill switch. Re-enabling asks first
     * and rolls back locally if the server cannot confirm.
     */
    private void setPhoneControlStopped(boolean stopped, Runnable refresh) {
        String screenAtTap = currentScreen;
        Runnable safeRefresh = () -> {
            if (refresh != null && screenAtTap.equals(currentScreen)) {
                refresh.run();
            }
        };
        if (stopped) {
            Store.setStopped(this, true);
            Store.log(this, "إيقاف فوري من التليفون");
            toast("⛔ اتوقف تحكم التليفون فورًا");
            safeRefresh.run();
            final String stopSession = Store.session(this);
            io(() -> {
                try {
                    Api.post(server(), "/api/phone/stop",
                            new JSONObject().put("stopped", true),
                            "Bearer " + stopSession);
                } catch (Exception e) {
                    runOnUiThread(() -> toast(
                            "التحكم موقوف على التليفون نفسه، بس السيرفر "
                                    + "ما أكدش الإيقاف: " + e.getMessage()));
                }
            });
            return;
        }
        confirmAction("تشغيل تحكم التليفون تاني؟",
                "X AI هيقدر ينفذ أوامر التحكم المؤكدة على تليفونك تاني. "
                        + "تقدر توقفه فورًا في أي وقت من هنا أو من القائمة.",
                "أيوه، شغّل التحكم", () -> {
                    Store.setStopped(this, false);
                    Store.log(this, "تشغيل التحكم من التليفون");
                    safeRefresh.run();
                    final String startSession = Store.session(this);
                    io(() -> {
                        try {
                            if (!sessionStill(startSession)) {
                                throw new IllegalStateException(
                                        "اتغير الحساب");
                            }
                            Api.post(server(), "/api/phone/stop",
                                    new JSONObject().put("stopped", false),
                                    "Bearer " + startSession);
                            runOnUiThread(() -> toast("التحكم اشتغل تاني"));
                        } catch (Exception e) {
                            Store.setStopped(this, true);
                            Store.log(this,
                                    "التشغيل اتلغى: السيرفر ما أكدش");
                            runOnUiThread(() -> {
                                toast("السيرفر ما أكدش التشغيل، فالتحكم "
                                        + "فضل موقوف: " + e.getMessage());
                                safeRefresh.run();
                            });
                        }
                    });
                });
    }

    // ------------------------------------------------- agent / tasks
    private String agentTaskFilter = "all";
    private String agentApprovalFilter = "pending";
    private String agentGoalDraft = "";
    private Runnable agentAutoRefresh;
    private int agentRefreshGeneration;
    private String agentLastSignature = "";

    private void stopAgentAutoRefresh() {
        if (agentAutoRefresh != null) {
            uiHandler.removeCallbacks(agentAutoRefresh);
            agentAutoRefresh = null;
        }
    }

    private String taskStatusAr(String status) {
        switch (status == null ? "" : status) {
            case "queued": return "في الطابور";
            case "running": return "شغالة";
            case "awaiting_approval": return "مستنية موافقتك";
            case "completed": return "خلصت ✓";
            case "failed": return "وقعت ✗";
            case "rejected": return "اترفضت";
            case "canceled": return "اتلغت";
            case "interrupted": return "اتقطعت";
            default: return status == null ? "" : status;
        }
    }

    /**
     * Agent screen: queue a task (single or multi), follow tasks,
     * and decide pending tool approvals — all on existing endpoints
     * (/api/agent/run, /api/agent/multi-run, /api/agent/tasks,
     * /api/approvals, /api/worker/status). Nothing here bypasses the
     * server approval gate; approving shows the exact preview first.
     */
    private void showAgentPanel() {
        enterScreen("agent");
        voiceMode = false;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("🤖 الوكيل والمهام",
                "اكتب هدف والوكيل هيشتغل عليه في الخلفية. أي خطوة حساسة "
                        + "هتقف لحد ما توافق عليها بنفسك هنا.",
                "رجوع للشات", v -> showChat()));

        LinearLayout goalCard = card();
        goalCard.addView(sectionHeader("🎯", "مهمة جديدة",
                "هدف واحد واضح، أو كذا هدف كل واحد في سطر لمهام متعددة."));
        EditText goal = input("اكتب الهدف… مثال: اعمل لي خطة مذاكرة أسبوع",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        goal.setSingleLine(false);
        goal.setMinLines(2);
        goal.setMaxLines(5);
        goal.setText(agentGoalDraft);
        goal.setSelection(goal.getText().length());
        goal.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence t, int a,
                    int b, int c) {}
            @Override public void onTextChanged(CharSequence t, int a,
                    int b, int c) { agentGoalDraft = t.toString(); }
            @Override public void afterTextChanged(Editable t) {}
        });
        goalCard.addView(goal, match());
        LinearLayout approvalsBox = column();
        LinearLayout tasksBox = column();
        TextView status = text("", 13, MUTED, false);
        LinearLayout runRow = row(Gravity.CENTER);
        Button run = primaryButton("▶ شغّل مهمة");
        run.setOnClickListener(v -> startAgentTask(goal, false,
                approvalsBox, tasksBox, status));
        runRow.addView(run, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        runRow.addView(spacer(dp(8)));
        Button multi = secondaryButton("مهام متعددة");
        multi.setOnClickListener(v -> startAgentTask(goal, true,
                approvalsBox, tasksBox, status));
        runRow.addView(multi, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        goalCard.addView(runRow, match());
        root.addView(goalCard, match());

        LinearLayout headRow = row(Gravity.CENTER_VERTICAL);
        TextView head = text("الموافقات والمهام", 18, WHITE, true);
        headRow.addView(head, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button refresh = secondaryButton("↻ تحديث");
        refresh.setOnClickListener(v -> {
            agentGoalDraft = goal.getText().toString();
            refreshAgent(approvalsBox, tasksBox, status);
        });
        headRow.addView(refresh);
        root.addView(headRow, match());
        root.addView(status, match());

        String[][] approvalFilters = {
                {"pending", "مستنية قراري"}, {"all", "كل الموافقات"}};
        LinearLayout approvalRow = row(Gravity.CENTER);
        for (String[] filter : approvalFilters) {
            Button chip = segmentButton(filter[1]);
            styleSegment(chip, filter[0].equals(agentApprovalFilter));
            chip.setOnClickListener(v -> {
                agentApprovalFilter = filter[0];
                agentGoalDraft = goal.getText().toString();
                showAgentPanel();
            });
            approvalRow.addView(chip, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }
        root.addView(approvalRow, match());
        root.addView(approvalsBox, match());

        String[][] taskFilters = {
                {"all", "كل المهام"}, {"open", "شغالة"},
                {"awaiting_approval", "مستنية موافقة"},
                {"done", "خلصت"}, {"bad", "وقعت/اتلغت"}};
        LinearLayout taskRow = row(Gravity.CENTER);
        for (String[] filter : taskFilters) {
            Button chip = segmentButton(filter[1]);
            chip.setTextSize(13);
            styleSegment(chip, filter[0].equals(agentTaskFilter));
            chip.setOnClickListener(v -> {
                agentTaskFilter = filter[0];
                agentGoalDraft = goal.getText().toString();
                showAgentPanel();
            });
            taskRow.addView(chip, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }
        root.addView(taskRow, match());
        root.addView(tasksBox, match());
        root.addView(bottomNav("settings"), match());

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        refreshAgent(approvalsBox, tasksBox, status);
        // Gentle auto-refresh while this screen is open (20s, slower
        // on weak/metered data); stopped by enterScreen elsewhere.
        stopAgentAutoRefresh();
        agentAutoRefresh = new Runnable() {
            @Override public void run() {
                if (!"agent".equals(currentScreen)) return;
                refreshAgent(approvalsBox, tasksBox, status, true);
                uiHandler.postDelayed(this,
                        isMeteredOrWeak() ? 45000 : 20000);
            }
        };
        uiHandler.postDelayed(agentAutoRefresh,
                isMeteredOrWeak() ? 45000 : 20000);
    }

    private void startAgentTask(EditText goalField, boolean multi,
                                LinearLayout approvalsBox,
                                LinearLayout tasksBox, TextView status) {
        String goal = goalField.getText().toString().trim();
        if (goal.isEmpty()) {
            toast("اكتب الهدف الأول");
            shake(goalField);
            return;
        }
        if (goal.length() > 4000) {
            toast("الهدف طويل أوي (الحد 4000 حرف)");
            shake(goalField);
            return;
        }
        confirmAction(multi ? "تشغيل مهام متعددة؟" : "تشغيل المهمة؟",
                "الهدف:\n" + truncate(goal, 500)
                        + "\n\nالوكيل هيشتغل في الخلفية، وأي خطوة حساسة "
                        + "هتقف مستنية موافقتك قبل ما تتنفذ.",
                "أيوه، شغّل", () -> {
                    if (!actionsInFlight.add("agent-run")) return;
                    status.setText("بنبعت المهمة للوكيل…");
                    final String runSession = Store.session(this);
                    io(() -> {
                        try {
                            if (!sessionStill(runSession)) {
                                throw new IllegalStateException(
                                        "اتغير الحساب، المهمة ما بدأتش");
                            }
                            JSONObject body = new JSONObject()
                                    .put("goal", goal);
                            JSONObject reply = Api.post(server(),
                                    multi ? "/api/agent/multi-run"
                                            : "/api/agent/run",
                                    body, "Bearer " + runSession);
                            runOnUiThread(() -> {
                                actionsInFlight.remove("agent-run");
                                if (!sessionStill(runSession)) return;
                                // Only clear the draft if it is still
                                // the goal that was just submitted.
                                if (goal.equals(agentGoalDraft.trim())) {
                                    agentGoalDraft = "";
                                    goalField.setText("");
                                }
                                toast("المهمة #" + reply.optInt("id")
                                        + " دخلت الطابور: "
                                        + taskStatusAr(reply.optString("status")));
                                refreshAgent(approvalsBox, tasksBox, status);
                            });
                        } catch (Exception e) {
                            runOnUiThread(() -> {
                                actionsInFlight.remove("agent-run");
                                status.setText("المهمة ما بدأتش: "
                                        + e.getMessage());
                            });
                        }
                    });
                });
    }

    private void refreshAgent(LinearLayout approvalsBox,
                              LinearLayout tasksBox, TextView status) {
        refreshAgent(approvalsBox, tasksBox, status, false);
    }

    private void refreshAgent(LinearLayout approvalsBox,
                              LinearLayout tasksBox, TextView status,
                              boolean quiet) {
        final int refreshGen = ++agentRefreshGeneration;
        final int refreshScreenGen = screenGeneration;
        final String refreshSession = Store.session(this);
        if (!quiet) {
            approvalsBox.removeAllViews();
            approvalsBox.addView(stateCard("⏳", "بنجيب الموافقات…", "لحظة واحدة."));
            tasksBox.removeAllViews();
            tasksBox.addView(stateCard("⏳", "بنجيب المهام…", "لحظة واحدة."));
        }
        String token = "Bearer " + refreshSession;
        io(() -> {
            StringBuilder note = new StringBuilder();
            JSONArray approvals = null;
            JSONArray tasks = null;
            try {
                JSONObject worker = Api.get(server(),
                        "/api/worker/status", token);
                note.append(worker.optBoolean("running")
                                ? "● الوكيل شغال" : "○ الوكيل واقف")
                        .append(" • في الطابور ").append(worker.optInt("queued"))
                        .append(" • خلص ").append(worker.optInt("runs"))
                        .append(" • وقع ").append(worker.optInt("failures"));
            } catch (Exception e) {
                note.append("حالة الوكيل مش معروفة: ").append(e.getMessage());
            }
            try {
                String path = "/api/approvals?limit=50"
                        + ("pending".equals(agentApprovalFilter)
                                ? "&status=pending" : "");
                approvals = Api.get(server(), path, token)
                        .optJSONArray("approvals");
            } catch (Exception e) {
                note.append("\nالموافقات ما جتش: ").append(e.getMessage());
            }
            try {
                tasks = Api.get(server(), "/api/agent/tasks?limit=50", token)
                        .optJSONArray("tasks");
            } catch (Exception e) {
                note.append("\nالمهام ما جتش: ").append(e.getMessage());
            }
            final JSONArray approvalsFinal = approvals;
            final JSONArray tasksFinal = tasks;
            final String noteFinal = note.toString();
            // Signature off the UI thread: stringifying 50 approvals
            // + 50 tasks to hash them janks the panel on refresh.
            final String signature = (approvalsFinal == null ? ""
                    : approvalsFinal.toString().hashCode() + ":"
                            + approvalsFinal.length())
                    + "|" + (tasksFinal == null ? ""
                            : tasksFinal.toString().hashCode() + ":"
                                    + tasksFinal.length())
                    + "|" + agentApprovalFilter + agentTaskFilter;
            runOnUiThread(() -> {
                if (refreshGen != agentRefreshGeneration
                        || refreshScreenGen != screenGeneration
                        || !sessionStill(refreshSession)
                        || !"agent".equals(currentScreen)) return;
                String stamp = new java.text.SimpleDateFormat(
                        "HH:mm:ss", Locale.US).format(new java.util.Date());
                status.setText(noteFinal + "\nآخر تحديث " + stamp
                        + " · بيتحدث لوحده وانت هنا");
                if (quiet && signature.equals(agentLastSignature)) {
                    return;  // nothing changed: keep scroll position
                }
                agentLastSignature = signature;
                approvalsBox.removeAllViews();
                if (approvalsFinal == null || approvalsFinal.length() == 0) {
                    approvalsBox.addView(stateCard("✅", "مفيش موافقات مستنية",
                            "أي خطوة حساسة هتظهر هنا قبل ما تتنفذ."));
                } else {
                    for (int i = 0; i < Math.min(30,
                            approvalsFinal.length()); i++) {
                        JSONObject approval = approvalsFinal.optJSONObject(i);
                        if (approval != null) {
                            approvalsBox.addView(approvalCard(approval,
                                    () -> refreshAgent(approvalsBox,
                                            tasksBox, status)), match());
                        }
                    }
                }
                tasksBox.removeAllViews();
                int shown = 0;
                if (tasksFinal != null) {
                    for (int i = 0; i < tasksFinal.length()
                            && shown < 40; i++) {
                        JSONObject task = tasksFinal.optJSONObject(i);
                        if (task == null || !taskMatchesFilter(task)) continue;
                        tasksBox.addView(taskCard(task), match());
                        shown++;
                    }
                }
                if (shown == 0) {
                    tasksBox.addView(stateCard("🗂", "مفيش مهام هنا",
                            "شغّل مهمة من فوق أو غيّر الفلتر ودوس تحديث."));
                }
            });
        });
    }

    private boolean taskMatchesFilter(JSONObject task) {
        String state = task.optString("status");
        switch (agentTaskFilter) {
            case "open":
                return "queued".equals(state) || "running".equals(state)
                        || "awaiting_approval".equals(state);
            case "awaiting_approval":
                return "awaiting_approval".equals(state);
            case "done":
                return "completed".equals(state);
            case "bad":
                return "failed".equals(state) || "rejected".equals(state)
                        || "canceled".equals(state)
                        || "interrupted".equals(state);
            default:
                return true;
        }
    }

    private LinearLayout approvalCard(JSONObject approval, Runnable after) {
        LinearLayout item = card();
        int id = approval.optInt("id");
        String state = approval.optString("status");
        boolean pending = "pending".equals(state)
                && !approval.optBoolean("expired");
        item.addView(sectionHeader(pending ? "✋" : "🧾",
                "موافقة #" + id + " — " + approval.optString("tool"),
                "الحالة: " + ("pending".equals(state)
                                ? "مستنية قرارك" : state)
                        + (approval.optBoolean("expired") ? " (منتهية)" : "")
                        + (approval.isNull("task_id") ? ""
                                : " • مهمة #" + approval.optInt("task_id"))
                        + (approval.optString("expires_at").isEmpty() ? ""
                                : "\nتنتهي: " + friendlyWhen(
                                        approval.optString("expires_at")))
                        + "\nاتعملت: " + friendlyWhen(
                                approval.optString("created_at"))));
        String preview = approval.optString("preview");
        if (!preview.isEmpty()) {
            item.addView(text("اللي هيتنفذ بالضبط:\n" + truncate(preview, 800),
                    14, WHITE, false), match());
        }
        String reason = approval.optString("reason");
        if (!reason.isEmpty()) {
            item.addView(text("السبب: " + truncate(reason, 300),
                    13, MUTED, false), match());
        }
        JSONObject args = approval.optJSONObject("args");
        if (args != null && args.length() > 0) {
            String pretty;
            try { pretty = args.toString(2); }
            catch (Exception e) { pretty = args.toString(); }
            TextView argsView = text("المدخلات:\n"
                    + truncate(pretty, 700), 12, MUTED, false);
            argsView.setTypeface(Typeface.MONOSPACE);
            item.addView(argsView, match());
        }
        if (!preview.isEmpty()) {
            Button copy = secondaryButton("📋 نسخ المعاينة");
            copy.setTextSize(13);
            copy.setOnClickListener(v -> {
                ClipboardManager clipboard = (ClipboardManager)
                        getSystemService(Context.CLIPBOARD_SERVICE);
                if (clipboard != null) {
                    clipboard.setPrimaryClip(ClipData.newPlainText(
                            "X AI approval", preview));
                    toast("اتنسخت المعاينة");
                }
            });
            item.addView(copy, match());
        }
        if (pending) {
            LinearLayout actions = row(Gravity.CENTER);
            Button approve = primaryButton("✅ أوافق");
            Button rejectRef[] = new Button[1];
            approve.setOnClickListener(v -> {
                approve.setEnabled(false);
                if (rejectRef[0] != null) rejectRef[0].setEnabled(false);
                decideApproval(approval, true, after);
            });
            actions.addView(approve, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            actions.addView(spacer(dp(8)));
            Button reject = dangerButton("✗ أرفض");
            rejectRef[0] = reject;
            reject.setOnClickListener(v -> {
                approve.setEnabled(false);
                reject.setEnabled(false);
                decideApproval(approval, false, after);
            });
            actions.addView(reject, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            item.addView(actions, match());
        }
        return item;
    }

    private void decideApproval(JSONObject approval, boolean approve,
                                Runnable after) {
        int id = approval.optInt("id");
        String preview = approval.optString("preview");
        confirmAction(approve ? "تأكيد الموافقة" : "تأكيد الرفض",
                (approve
                        ? "الخطوة دي هتتنفذ مرة واحدة بس بالمدخلات دي:\n"
                        : "الخطوة دي مش هتتنفذ:\n")
                        + truncate(preview.isEmpty()
                                ? approval.optString("tool") : preview, 600),
                approve ? "أيوه، أوافق ونفّذ" : "أيوه، ارفض",
                () -> agentPost("/api/approvals/" + id
                                + (approve ? "/approve" : "/reject"),
                        approve ? "اتسجلت موافقتك والخطوة دخلت التنفيذ"
                                : "اتسجل رفضك والخطوة ما اتنفذتش",
                        after));
    }

    private LinearLayout taskCard(JSONObject task) {
        long id = task.optLong("id");
        String state = task.optString("status");
        String detail = task.optString("error");
        if (detail.isEmpty()) detail = task.optString("result");
        LinearLayout item = listCard(
                "awaiting_approval".equals(state) ? "✋"
                        : "completed".equals(state) ? "✅"
                        : "failed".equals(state) ? "✗" : "🤖",
                "#" + id + " — " + truncate(task.optString("goal"), 90),
                taskStatusAr(state) + " • " + task.optString("created_at")
                        + (detail.isEmpty() ? ""
                                : "\n" + truncate(detail, 160)));
        item.setOnClickListener(v -> showAgentTaskDetail(id));
        return item;
    }

    private void showAgentTaskDetail(long taskId) {
        enterScreen("agent");
        stopAgentAutoRefresh();
        final int generation = screenGeneration;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("مهمة #" + taskId,
                "الهدف والخطوات والنتيجة والموافقات المرتبطة بيها.",
                "رجوع للمهام", v -> showAgentPanel()));
        LinearLayout list = column();
        root.addView(list, match());
        list.addView(stateCard("⏳", "بنجيب المهمة…", "لحظة واحدة."));
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        final String taskSession = Store.session(this);
        io(() -> {
            try {
                JSONObject task = Api.get(server(),
                        "/api/agent/tasks/" + taskId,
                        "Bearer " + taskSession);
                runOnUiThread(() -> {
                    if (generation == screenGeneration) {
                        renderAgentTaskDetail(list, task);
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("⚠️", "المهمة ما جتش",
                            e.getMessage()));
                });
            }
        });
    }

    private void renderAgentTaskDetail(LinearLayout list, JSONObject task) {
        list.removeAllViews();
        long id = task.optLong("id");
        String state = task.optString("status");
        StringBuilder body = new StringBuilder()
                .append("الحالة: ").append(taskStatusAr(state))
                .append("\nاتعملت: ").append(task.optString("created_at"))
                .append("\nآخر تحديث: ").append(task.optString("updated_at"));
        if (!task.optString("result").isEmpty()) {
            body.append("\n\nالنتيجة:\n")
                    .append(truncate(task.optString("result"), 3000));
        }
        if (!task.optString("error").isEmpty()) {
            body.append("\n\nالخطأ:\n")
                    .append(truncate(task.optString("error"), 1000));
        }
        list.addView(stateCard("🎯", truncate(task.optString("goal"), 160),
                body.toString()), match());
        JSONArray steps = task.optJSONArray("steps");
        if (steps != null && steps.length() > 0) {
            list.addView(text("الخطوات", 17, WHITE, true), match());
            for (int i = 0; i < steps.length(); i++) {
                JSONObject step = steps.optJSONObject(i);
                if (step == null) continue;
                String out = step.optString("output");
                if (out.isEmpty()) out = step.optString("error");
                list.addView(listCard("•",
                        (i + 1) + ". " + truncate(
                                step.optString("description",
                                        step.optString("tool")), 120),
                        step.optString("status")
                                + (out.isEmpty() ? ""
                                        : "\n" + truncate(out, 400))), match());
            }
        }
        JSONArray approvals = task.optJSONArray("approvals");
        if (approvals != null && approvals.length() > 0) {
            list.addView(text("موافقات المهمة", 17, WHITE, true), match());
            for (int i = 0; i < approvals.length(); i++) {
                JSONObject approval = approvals.optJSONObject(i);
                if (approval != null) {
                    list.addView(approvalCard(approval,
                            () -> showAgentTaskDetail(id)), match());
                }
            }
        }
        boolean open = "queued".equals(state) || "running".equals(state)
                || "awaiting_approval".equals(state);
        if (open) {
            Button cancel = dangerButton("⛔ إلغاء المهمة");
            cancel.setOnClickListener(v -> confirmAction("إلغاء المهمة؟",
                    "المهمة وخطواتها اللي لسه ما اتنفذتش وموافقاتها "
                            + "المفتوحة هيتوقفوا.",
                    "أيوه، ألغي المهمة",
                    () -> agentPost("/api/agent/tasks/" + id + "/cancel",
                            "اتلغت المهمة", () -> showAgentTaskDetail(id))));
            list.addView(cancel, match());
        }
        if ("running".equals(state) || "awaiting_approval".equals(state)) {
            Button resume = secondaryButton("↻ كمّل المهمة");
            resume.setOnClickListener(v -> agentPost(
                    "/api/agent/tasks/" + id + "/resume",
                    "المهمة رجعت للطابور عشان تكمل",
                    () -> showAgentTaskDetail(id)));
            list.addView(resume, match());
        }
        if ("failed".equals(state) || "rejected".equals(state)
                || "canceled".equals(state)) {
            Button retry = primaryButton("↻ حاول تاني كمهمة جديدة");
            retry.setOnClickListener(v -> confirmAction("إعادة المحاولة؟",
                    "هيتعمل محاولة جديدة لنفس الهدف، وأي خطوة حساسة "
                            + "هتحتاج موافقة جديدة.",
                    "أيوه، حاول تاني",
                    () -> agentPost("/api/agent/tasks/" + id + "/retry",
                            "بدأت محاولة جديدة", this::showAgentPanel)));
            list.addView(retry, match());
        }
        Button refresh = secondaryButton("↻ تحديث المهمة");
        refresh.setOnClickListener(v -> showAgentTaskDetail(id));
        list.addView(refresh, match());
    }

    private void agentPost(String path, String successMessage, Runnable after) {
        if (!actionsInFlight.add(path)) {
            toast("الطلب ده شغال بالفعل، استنى لحظة.");
            return;
        }
        final String agentSession = Store.session(this);
        io(() -> {
            try {
                if (!sessionStill(agentSession)) {
                    throw new IllegalStateException(
                            "اتغير الحساب، الطلب ما اتنفذش");
                }
                JSONObject body = new JSONObject()
                        .put("note", "من تطبيق أندرويد")
                        .put("decided_by", "android-app")
                        .put("reason", "من تطبيق أندرويد");
                Api.post(server(), path, body,
                        "Bearer " + agentSession);
                runOnUiThread(() -> {
                    actionsInFlight.remove(path);
                    if (!sessionStill(agentSession)) return;
                    toast(successMessage);
                    if (after != null) after.run();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    actionsInFlight.remove(path);
                    toast("ما نفعش: " + e.getMessage());
                });
            }
        });
    }

    /** Owner Admin Dashboard: stats -> search any user (e.g. محمد) ->
     *  account (email/id/dates/usage) -> conversations -> messages with a
     *  stated, audit-logged reason. Server enforces owner/admin roles. */
    private String ownerMyRole = "user";
    private String ownerRoleFilter = "";
    private String ownerStatusFilter = "";
    private String ownerSort = "created_at";

    private void showOwnerPanel() { showOwnerPanel(""); }

    private void showOwnerPanel(String query) {
        enterScreen("owner");
        final int generation = screenGeneration;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("👑 لوحة المالك",
                "إحصائيات وبحث أي مستخدم وحسابه ومحادثاته وسجل استخدامه. "
                + "كل اطلاع بيتسجل في Audit Log.",
                "رجوع للإعدادات", v -> showSettings()));
        EditText search = input("ابحث بالاسم (محمد) أو الإيميل أو المعرف",
                InputType.TYPE_CLASS_TEXT);
        search.setText(query);
        search.setSelection(search.getText().length());
        search.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        search.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_SEARCH) {
                showOwnerPanel(search.getText().toString().trim());
                return true;
            }
            return false;
        });
        root.addView(search, match());
        LinearLayout searchRow = row(Gravity.CENTER);
        Button go = primaryButton("🔎 بحث");
        go.setOnClickListener(v -> showOwnerPanel(search.getText().toString().trim()));
        searchRow.addView(go, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        searchRow.addView(spacer(dp(8)));
        Button refreshOwner = secondaryButton("↻ تحديث");
        refreshOwner.setOnClickListener(v ->
                showOwnerPanel(search.getText().toString().trim()));
        searchRow.addView(refreshOwner, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        root.addView(searchRow, match());
        // Role / status filters + sort, all applied by the server
        // (role/status/sort query params), never faked locally.
        String[][] roleFilters = {
                {"", "كل الأدوار"}, {"admin", "مشرفين"},
                {"user", "مستخدمين"}};
        LinearLayout roleRow = row(Gravity.CENTER);
        for (String[] filter : roleFilters) {
            Button chip = segmentButton(filter[1]);
            styleSegment(chip, filter[0].equals(ownerRoleFilter));
            chip.setOnClickListener(v -> {
                ownerRoleFilter = filter[0];
                showOwnerPanel(search.getText().toString().trim());
            });
            roleRow.addView(chip, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }
        root.addView(roleRow, match());
        String[][] statusFilters = {
                {"", "كل الحالات"}, {"active", "نشطين"},
                {"disabled", "موقوفين"}};
        LinearLayout statusRow = row(Gravity.CENTER);
        for (String[] filter : statusFilters) {
            Button chip = segmentButton(filter[1]);
            styleSegment(chip, filter[0].equals(ownerStatusFilter));
            chip.setOnClickListener(v -> {
                ownerStatusFilter = filter[0];
                showOwnerPanel(search.getText().toString().trim());
            });
            statusRow.addView(chip, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }
        root.addView(statusRow, match());
        String[][] sortOptions = {
                {"created_at", "الأحدث"}, {"last_seen", "آخر نشاط"},
                {"conversations", "الأكثر محادثات"},
                {"requests", "الأكثر طلبات"}, {"username", "الاسم"}};
        LinearLayout sortRow = row(Gravity.CENTER);
        for (String[] filter : sortOptions) {
            Button chip = segmentButton(filter[1]);
            chip.setTextSize(12);
            styleSegment(chip, filter[0].equals(ownerSort));
            chip.setOnClickListener(v -> {
                ownerSort = filter[0];
                showOwnerPanel(search.getText().toString().trim());
            });
            sortRow.addView(chip, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }
        root.addView(sortRow, match());
        Button auditBtn = secondaryButton("🧾 سجل التدقيق والتنبيهات الأمنية (للمالك)");
        auditBtn.setOnClickListener(v -> showOwnerAudit());
        root.addView(auditBtn, match());
        LinearLayout list = column();
        root.addView(list, match());
        root.addView(bottomNav("settings"), match());
        list.addView(stateCard("⏳", "بيتحمل اللوحة…", "لحظة واحدة."));
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        final String panelSession = Store.session(this);
        io(() -> {
            try {
                String token = "Bearer " + panelSession;
                JSONObject overview = Api.get(server(), "/api/admin/overview", token);
                final String myRole = overview.optString("your_role", "user");
                String usersPath = "/api/admin/users?per_page=50"
                        + "&q=" + Api.queryEncode(query)
                        + "&role=" + Api.queryEncode(ownerRoleFilter)
                        + "&status=" + Api.queryEncode(ownerStatusFilter)
                        + "&sort=" + Api.queryEncode(ownerSort);
                JSONObject reply = Api.get(server(), usersPath, token);
                JSONArray users = reply.optJSONArray("users");
                JSONObject st = overview.optJSONObject("stats");
                runOnUiThread(() -> {
                    if (generation != screenGeneration
                            || !sessionStill(panelSession)) return;
                    ownerMyRole = myRole;
                    list.removeAllViews();
                    if (st != null) {
                        list.addView(stateCard("📊",
                                "دورك: " + ("owner".equals(ownerMyRole) ? "👑 المالك" : "مشرف"),
                                "مستخدمون " + st.optInt("total_users")
                                + " • نشطين 24 ساعة " + st.optInt("active_24h")
                                + " • نشطين 7 أيام " + st.optInt("active_7d")
                                + " • جدد النهاردة " + st.optInt("new_today")
                                + "\nمشرفون " + st.optInt("admins")
                                + " • موقوفون " + st.optInt("disabled_users")
                                + " • محادثات " + st.optInt("conversations")
                                + " • رسائل " + st.optInt("messages")
                                + "\nطلبات النهاردة " + st.optInt("requests_today")
                                + " / إجمالي " + st.optInt("requests_total")
                                + " • مهام " + st.optInt("tasks_total")
                                + " • جلسات نشطة " + st.optInt("active_sessions")
                                + "\nدخول فاشل 24 ساعة " + st.optInt("failed_logins_24h")));
                    }
                    list.addView(stateCard("👥",
                            "النتائج: " + reply.optInt("total", 0)
                                    + " مستخدم",
                            "فلتر الدور والحالة والترتيب مطبقين من السيرفر. "
                                    + "دوس تحديث لأحدث بيانات."));
                    if (users == null || users.length() == 0) {
                        list.addView(stateCard("👥", "لا نتائج",
                                "مفيش مستخدم مطابق للبحث والفلاتر دي."));
                        return;
                    }
                    for (int i = 0; i < users.length(); i++) {
                        JSONObject u = users.optJSONObject(i);
                        if (u == null) continue;
                        String name = u.optString("display_name");
                        if (name.isEmpty()) name = u.optString("username");
                        String email = u.optString("email");
                        LinearLayout item = listCard(
                                name.isEmpty() ? "?" : name.substring(0, 1),
                                name + ("owner".equals(u.optString("effective_role")) ? " 👑"
                                        : "admin".equals(u.optString("effective_role")) ? " 🛡️" : ""),
                                (email.isEmpty() ? u.optString("username") : email)
                                + " • معرف " + u.optInt("id")
                                + " • " + u.optString("effective_role")
                                + " • " + u.optString("status")
                                + "\n" + u.optInt("conversations") + " محادثة • "
                                + u.optInt("messages") + " رسالة • "
                                + u.optInt("requests") + " طلب"
                                + "\nاتعمل " + friendlyWhen(u.optString("created_at"))
                                + " • آخر نشاط " + friendlyWhen(u.optString("last_seen_at", "—")));
                        String uid = u.optString("id");
                        String label = name;
                        item.setOnClickListener(v -> showOwnerUserDetail(uid, label));
                        list.addView(item, match());
                        if (i < 8) animateIn(item, i * 35L);
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("⚠️", "ما اتفتحتش اللوحة",
                            e.getMessage() + "\nاللوحة للمالك والمشرفين بس، "
                            + "والتحقق في السيرفر."));
                });
            }
        });
    }

    private void ownerPost(String path, JSONObject body, Runnable after) {
        ownerPost(path, body, "اتنفذ الإجراء واتسجل في التدقيق", after);
    }

    private void ownerPost(String path, JSONObject body,
                           String successMessage, Runnable after) {
        if (!actionsInFlight.add(path)) {
            toast("الإجراء ده شغال بالفعل، استنى لحظة.");
            return;
        }
        final String ownerSession = Store.session(this);
        io(() -> {
            try {
                if (!sessionStill(ownerSession)) {
                    throw new IllegalStateException(
                            "اتغير الحساب، الإجراء ما اتنفذش");
                }
                Api.post(server(), path, body, "Bearer " + ownerSession);
                runOnUiThread(() -> {
                    actionsInFlight.remove(path);
                    if (!sessionStill(ownerSession)) return;
                    toast(successMessage);
                    if (after != null) after.run();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    actionsInFlight.remove(path);
                    toast("ما نفعش: " + e.getMessage());
                });
            }
        });
    }

    private void showOwnerUserDetail(String userId, String label) {
        enterScreen("owner");
        final int generation = screenGeneration;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("حساب " + label,
                "الإيميل والمعرف والتواريخ وسجل الاستخدام والصلاحيات.",
                "رجوع للمستخدمين", v -> showOwnerPanel()));
        LinearLayout list = column();
        root.addView(list, match());
        list.addView(stateCard("⏳", "بيتحمل الحساب…", "لحظة واحدة."));
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        final String detailSession = Store.session(this);
        io(() -> {
            try {
                JSONObject reply = Api.get(server(), "/api/admin/users/"
                                + Api.queryEncode(userId),
                        "Bearer " + detailSession);
                JSONObject u = reply.optJSONObject("user");
                JSONArray usage = reply.optJSONArray("usage_by_kind");
                JSONArray recent = reply.optJSONArray("recent_usage");
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    if (u == null) return;
                    StringBuilder use = new StringBuilder();
                    if (usage != null) for (int i = 0; i < usage.length(); i++) {
                        JSONObject k = usage.optJSONObject(i);
                        if (k != null) use.append(k.optString("kind"))
                                .append(" ").append(k.optInt("n")).append(" • ");
                    }
                    StringBuilder rec = new StringBuilder();
                    if (recent != null) for (int i = 0; i < Math.min(5, recent.length()); i++) {
                        JSONObject k = recent.optJSONObject(i);
                        if (k != null) rec.append(k.optString("path")).append(" ")
                                .append(k.optString("created_at")).append("\n");
                    }
                    list.addView(stateCard("👤",
                            u.optString("display_name", u.optString("username")),
                            "الإيميل: " + u.optString("email", "—")
                            + "\nالمعرف: " + u.optInt("id")
                            + " • الدور: " + u.optString("effective_role")
                            + " • الحالة: " + u.optString("status")
                            + "\nاتعمل: " + u.optString("created_at")
                            + "\nآخر دخول: " + u.optString("last_login_at", "—")
                            + "\nآخر نشاط: " + u.optString("last_seen_at", "—")
                            + "\nمحادثات " + u.optInt("conversations")
                            + " • رسائل " + u.optInt("messages")
                            + " • طلبات " + u.optInt("requests")
                            + " • مهام " + u.optInt("tasks")
                            + " • جلسات نشطة " + u.optInt("active_sessions")
                            + "\nاستخدام: " + use
                            + "\nآخر استخدام:\n" + rec));
                    Button convs = primaryButton("💬 محادثاته");
                    convs.setOnClickListener(v -> showOwnerConversations(userId, label));
                    list.addView(convs, match());
                    Button refreshDetail = secondaryButton("↻ تحديث بيانات الحساب");
                    refreshDetail.setOnClickListener(v ->
                            showOwnerUserDetail(userId, label));
                    list.addView(refreshDetail, match());
                    boolean targetOwner = "owner".equals(u.optString("effective_role"));
                    boolean canManage = !targetOwner && ("owner".equals(ownerMyRole)
                            || "user".equals(u.optString("effective_role")));
                    if (canManage) {
                        boolean active = "active".equals(u.optString("status"));
                        Button status = secondaryButton(active ? "⛔ إيقاف الحساب" : "✅ تفعيل الحساب");
                        status.setOnClickListener(v -> confirmAction(
                                active ? "إيقاف حساب " + label + "؟"
                                        : "تفعيل حساب " + label + "؟",
                                active
                                        ? "المستخدم مش هيقدر يستخدم حسابه، "
                                                + "وجلساته الحالية هتنتهي. "
                                                + "الإجراء هيتسجل في التدقيق."
                                        : "المستخدم هيقدر يدخل حسابه تاني. "
                                                + "الإجراء هيتسجل في التدقيق.",
                                active ? "أيوه، أوقف الحساب" : "أيوه، فعّل الحساب",
                                () -> {
                                    JSONObject body = new JSONObject();
                                    try { body.put("status", active ? "disabled" : "active"); }
                                    catch (Exception ignored) {}
                                    ownerPost("/api/admin/users/" + userId + "/status", body,
                                            active ? "اتوقف الحساب" : "اتفعّل الحساب",
                                            () -> showOwnerUserDetail(userId, label));
                                }));
                        list.addView(status, match());
                        Button revoke = secondaryButton("🔐 إنهاء كل جلساته");
                        revoke.setOnClickListener(v -> confirmAction(
                                "إنهاء كل جلسات " + label + "؟",
                                "هيتسجل خروجه من كل أجهزته فورًا وهيحتاج "
                                        + "يدخل من جديد. الإجراء هيتسجل في التدقيق.",
                                "أيوه، انهي الجلسات",
                                () -> ownerPost(
                                        "/api/admin/users/" + userId + "/revoke-sessions",
                                        new JSONObject(), "انتهت كل جلساته",
                                        () -> showOwnerUserDetail(userId, label))));
                        list.addView(revoke, match());
                    }
                    if ("owner".equals(ownerMyRole) && !targetOwner) {
                        boolean isAdmin = "admin".equals(u.optString("effective_role"));
                        Button role = secondaryButton(isAdmin
                                ? "🛡️ إلغاء الإشراف" : "🛡️ تعيين مشرف");
                        role.setOnClickListener(v -> confirmAction(
                                isAdmin ? "إلغاء إشراف " + label + "؟"
                                        : "تعيين " + label + " مشرف؟",
                                isAdmin
                                        ? "هيفقد صلاحيات الإشراف ويرجع مستخدم عادي."
                                        : "هيقدر يشوف المستخدمين والمحادثات ويدير "
                                                + "المستخدمين العاديين، وكل اطلاع "
                                                + "هيتسجل في التدقيق.",
                                isAdmin ? "أيوه، ألغي الإشراف" : "أيوه، عيّنه مشرف",
                                () -> {
                                    JSONObject body = new JSONObject();
                                    try { body.put("role", isAdmin ? "user" : "admin"); }
                                    catch (Exception ignored) {}
                                    ownerPost("/api/admin/users/" + userId + "/role", body,
                                            isAdmin ? "اتلغى الإشراف" : "بقى مشرف",
                                            () -> showOwnerUserDetail(userId, label));
                                }));
                        list.addView(role, match());
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("⚠️", "فشل التحميل", e.getMessage()));
                });
            }
        });
    }

    private void showOwnerAudit() { showOwnerAudit(""); }

    private void showOwnerAudit(String query) {
        enterScreen("owner");
        final int generation = screenGeneration;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("🧾 التدقيق والتنبيهات",
                "للمالك بس. كل اطلاع وإجراء ومحاولة مرفوضة متسجلة.",
                "رجوع للوحة", v -> showOwnerPanel()));
        EditText auditSearch = input("ابحث في سجل التدقيق (إجراء أو مستخدم)",
                InputType.TYPE_CLASS_TEXT);
        auditSearch.setText(query);
        auditSearch.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        auditSearch.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_SEARCH) {
                showOwnerAudit(auditSearch.getText().toString().trim());
                return true;
            }
            return false;
        });
        root.addView(auditSearch, match());
        LinearLayout auditActions = row(Gravity.CENTER);
        Button auditGo = primaryButton("🔎 بحث");
        auditGo.setOnClickListener(v ->
                showOwnerAudit(auditSearch.getText().toString().trim()));
        auditActions.addView(auditGo, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        auditActions.addView(spacer(dp(8)));
        Button auditRefresh = secondaryButton("↻ تحديث");
        auditRefresh.setOnClickListener(v ->
                showOwnerAudit(auditSearch.getText().toString().trim()));
        auditActions.addView(auditRefresh, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        root.addView(auditActions, match());
        LinearLayout list = column();
        root.addView(list, match());
        list.addView(stateCard("⏳", "بيتحمل…", "لحظة واحدة."));
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        final String auditSession = Store.session(this);
        io(() -> {
            try {
                String token = "Bearer " + auditSession;
                JSONObject alerts = Api.get(server(), "/api/admin/alerts?limit=50", token);
                JSONObject audit = Api.get(server(),
                        "/api/admin/audit?per_page=50&q="
                                + Api.queryEncode(query), token);
                JSONArray alertRows = alerts.optJSONArray("alerts");
                JSONArray entries = audit.optJSONArray("entries");
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("🚨", "تنبيهات أمنية",
                            "وصول مرفوض 24 ساعة: "
                            + alerts.optInt("refused_admin_access_24h")
                            + " • دخول فاشل آخر ساعة: "
                            + alerts.optInt("failed_logins_1h")));
                    if (alertRows != null) for (int i = 0; i < alertRows.length(); i++) {
                        JSONObject a = alertRows.optJSONObject(i);
                        if (a == null) continue;
                        list.addView(listCard("🚨", a.optString("action"),
                                a.optString("ts") + " • " + a.optString("actor")
                                + "\n" + a.optString("detail")), match());
                    }
                    list.addView(stateCard("🧾", "Audit Log", "آخر العمليات المسجلة."));
                    if (entries != null) for (int i = 0; i < entries.length(); i++) {
                        JSONObject e = entries.optJSONObject(i);
                        if (e == null) continue;
                        list.addView(listCard("🧾", e.optString("action"),
                                e.optString("ts") + " • " + e.optString("actor")
                                + " • " + e.optString("outcome")
                                + "\n" + e.optString("detail")), match());
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("⚠️", "للمالك بس", e.getMessage()));
                });
            }
        });
    }

    private void showOwnerConversations(String userId, String username) {
        showOwnerConversations(userId, username, "");
    }

    private void showOwnerConversations(String userId, String username,
                                        String query) {
        enterScreen("owner");
        final int generation = screenGeneration;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar("محادثات " + username,
                "دوس على أي محادثة واكتب سبب الاطلاع عشان يتسجل.",
                "رجوع للحساب", v -> showOwnerUserDetail(userId, username)));
        EditText convSearch = input("ابحث في عناوين محادثاته",
                InputType.TYPE_CLASS_TEXT);
        convSearch.setText(query);
        convSearch.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        convSearch.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_SEARCH) {
                showOwnerConversations(userId, username,
                        convSearch.getText().toString().trim());
                return true;
            }
            return false;
        });
        root.addView(convSearch, match());
        LinearLayout convActions = row(Gravity.CENTER);
        Button convGo = primaryButton("🔎 بحث في المحادثات");
        convGo.setOnClickListener(v -> showOwnerConversations(userId, username,
                convSearch.getText().toString().trim()));
        convActions.addView(convGo, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        convActions.addView(spacer(dp(8)));
        Button convRefresh = secondaryButton("↻ تحديث");
        convRefresh.setOnClickListener(v -> showOwnerConversations(
                userId, username, convSearch.getText().toString().trim()));
        convActions.addView(convRefresh, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        root.addView(convActions, match());
        LinearLayout list = column();
        root.addView(list, match());
        list.addView(stateCard("⏳", "بيتحمل…", "لحظة واحدة."));
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        final String convsSession = Store.session(this);
        io(() -> {
            try {
                JSONObject reply = Api.get(server(),
                        "/api/admin/users/" + Api.queryEncode(userId)
                                + "/conversations?per_page=50&q="
                                + Api.queryEncode(query),
                        "Bearer " + convsSession);
                JSONArray convs = reply.optJSONArray("conversations");
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("💬",
                            "المحادثات: " + reply.optInt("total", 0),
                            query.isEmpty() ? "كل محادثات المستخدم ده."
                                    : "نتائج البحث عن: " + query));
                    if (convs == null || convs.length() == 0) {
                        list.addView(stateCard("💬", "مفيش محادثات",
                                query.isEmpty()
                                        ? "المستخدم ده لسه ما بدأش محادثة."
                                        : "مفيش محادثة مطابقة للبحث ده."));
                        return;
                    }
                    for (int i = 0; i < convs.length(); i++) {
                        JSONObject cv = convs.optJSONObject(i);
                        if (cv == null) continue;
                        String title = cv.optString("title", "محادثة");
                        LinearLayout item = listCard("💬", title,
                                cv.optInt("messages") + " رسالة • بدأت "
                                + cv.optString("created_at")
                                + " • آخر رسالة " + cv.optString("last_message_at", "—"));
                        String cid = cv.optString("id");
                        item.setOnClickListener(v -> askOwnerReason(cid, title));
                        list.addView(item, match());
                        if (i < 8) animateIn(item, i * 35L);
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("⚠️", "فشل التحميل", e.getMessage()));
                });
            }
        });
    }

    private void askOwnerReason(String conversationId, String title) {
        EditText reason = input("سبب الاطلاع (تشغيل/أمان/دعم)",
                InputType.TYPE_CLASS_TEXT);
        reason.setText("دعم فني");
        new AlertDialog.Builder(this)
                .setTitle("اطلاع مسجل على محادثة")
                .setMessage("سياسة الخصوصية المعلنة بتسمح للإدارة بالاطلاع "
                        + "للتشغيل والأمان والدعم، وكل اطلاع بيتسجل في Audit Log.")
                .setView(reason)
                .setPositiveButton("افتح وسجل", (d, w) ->
                        showOwnerMessages(conversationId, title,
                                reason.getText().toString().trim()))
                .setNegativeButton("إلغاء", null)
                .show();
    }

    private void showOwnerMessages(String conversationId, String title,
                                   String reason) {
        enterScreen("owner");
        final int generation = screenGeneration;
        LinearLayout root = column();
        root.setBackground(screenBg());
        root.setPadding(sidePadding(20), dp(20), sidePadding(20), dp(20));
        root.addView(topBar(title,
                "رسائل المحادثة بالترتيب. الاطلاع متسجل بسبب: " + reason,
                "رجوع للوحة", v -> showOwnerPanel()));
        LinearLayout list = column();
        root.addView(list, match());
        list.addView(stateCard("⏳", "بيتحمل…", "لحظة واحدة."));
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.setFillViewport(true);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        final String msgsSession = Store.session(this);
        io(() -> {
            try {
                String r = Api.queryEncode(
                        reason.isEmpty() ? "دعم فني" : reason);
                JSONObject reply = Api.get(server(),
                        "/api/admin/conversations/"
                                + Api.queryEncode(conversationId)
                                + "/messages?per_page=60&reason=" + r,
                        "Bearer " + msgsSession);
                JSONArray msgs = reply.optJSONArray("messages");
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    if (msgs == null || msgs.length() == 0) {
                        list.addView(stateCard("💬", "مفيش رسائل",
                                "المحادثة دي فاضية."));
                        return;
                    }
                    for (int i = 0; i < msgs.length(); i++) {
                        JSONObject m = msgs.optJSONObject(i);
                        if (m == null) continue;
                        boolean mine = "user".equals(m.optString("role"));
                        LinearLayout item = card();
                        LinearLayout who = row(Gravity.CENTER_VERTICAL);
                        who.addView(pill(mine ? "المستخدم" : "X AI",
                                mine ? Color.WHITE : GREEN, mine ? GREEN : GREEN_SOFT));
                        item.addView(who, match());
                        item.addView(text(m.optString("created_at"), 12, MUTED, false));
                        item.addView(text(m.optString("content"), 15, WHITE, false));
                        list.addView(item, match());
                        if (i < 8) animateIn(item, i * 35L);
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (generation != screenGeneration) return;
                    list.removeAllViews();
                    list.addView(stateCard("⚠️", "فشل التحميل", e.getMessage()));
                });
            }
        });
    }

    // ------------------------------------------------------- design system
    private void animateScreen(View root) {
        animateIn(root, 0);
    }

    private void animateIn(View view, long delayMs) {
        if (reducedMotion || view == null) return;
        AnimationSet enter = new AnimationSet(true);
        enter.addAnimation(new AlphaAnimation(0f, 1f));
        enter.addAnimation(new TranslateAnimation(0, 0, dp(20), 0));
        enter.addAnimation(new ScaleAnimation(0.985f, 1f, 0.985f, 1f,
                Animation.RELATIVE_TO_SELF, 0.5f,
                Animation.RELATIVE_TO_SELF, 0.5f));
        enter.setDuration(260);
        enter.setStartOffset(delayMs);
        enter.setInterpolator(new DecelerateInterpolator());
        view.startAnimation(enter);
    }

    private void stagger(LinearLayout parent) {
        if (reducedMotion) return;
        int count = Math.min(parent.getChildCount(), 8);
        for (int i = 0; i < count; i++) {
            animateIn(parent.getChildAt(i), i * 40L);
        }
    }

    private void pulseView(View view, float scale, long durationMs) {
        if (reducedMotion || view == null) return;
        ScaleAnimation pulse = new ScaleAnimation(
                1.0f, scale, 1.0f, scale,
                Animation.RELATIVE_TO_SELF, 0.5f,
                Animation.RELATIVE_TO_SELF, 0.5f);
        pulse.setDuration(durationMs);
        pulse.setRepeatCount(Animation.INFINITE);
        pulse.setRepeatMode(Animation.REVERSE);
        pulse.setInterpolator(new DecelerateInterpolator());
        view.startAnimation(pulse);
    }

    private void shake(View view) {
        if (reducedMotion || view == null) return;
        TranslateAnimation shake = new TranslateAnimation(
                -dp(7), dp(7), 0, 0);
        shake.setDuration(55);
        shake.setRepeatCount(5);
        shake.setRepeatMode(Animation.REVERSE);
        view.startAnimation(shake);
    }

    /** Press feedback: a soft scale-down that never eats the click. */
    private void addPressFeedback(View view) {
        if (reducedMotion) return;
        view.setOnTouchListener((v, event) -> {
            switch (event.getActionMasked()) {
                case android.view.MotionEvent.ACTION_DOWN:
                    v.animate().scaleX(0.965f).scaleY(0.965f)
                            .setDuration(90).start();
                    break;
                case android.view.MotionEvent.ACTION_UP:
                case android.view.MotionEvent.ACTION_CANCEL:
                    v.animate().scaleX(1f).scaleY(1f)
                            .setDuration(140).start();
                    break;
                default:
                    break;
            }
            return false;
        });
    }

    private GradientDrawable gradient(int[] colors,
            GradientDrawable.Orientation orientation,
            int radius, int strokeWidth, int strokeColor) {
        GradientDrawable bg = new GradientDrawable(orientation, colors);
        bg.setCornerRadius(radius);
        if (strokeWidth > 0) bg.setStroke(strokeWidth, strokeColor);
        return bg;
    }

    private GradientDrawable screenBg() {
        // 2040 aurora field: electric-blue core of light dissolving
        // into deep-space black. No panels, no rectangles.
        GradientDrawable bg = new GradientDrawable(
                GradientDrawable.Orientation.TL_BR,
                lightTheme
                        ? new int[]{BG2, Color.rgb(224, 238, 255), BG}
                        : new int[]{BG2, Color.rgb(2, 8, 24), BG});
        bg.setGradientType(GradientDrawable.RADIAL_GRADIENT);
        bg.setGradientCenter(0.82f, 0.02f);
        bg.setGradientRadius(dp(620));
        return bg;
    }

    /** Bottom navigation: شات / لايف / محادثات / إعدادات. The active
     *  tab is a blue pill with black text; the rest stay quiet. */
    private LinearLayout bottomNav(String active) {
        LinearLayout nav = row(Gravity.CENTER);
        nav.setPadding(dp(6), dp(6), dp(6), dp(6));
        nav.setBackground(gradient(new int[]{CARD, SURFACE},
                GradientDrawable.Orientation.LEFT_RIGHT, dp(999), dp(1),
                BORDER_SOFT));
        nav.setElevation(dp(16));
        String[][] tabs = {
                {"chat", "💬 شات", "شات"}, {"live", "🎙 لايف", "لايف"},
                {"conversations", "☰ محادثات", "المحادثات"},
                {"settings", "⚙ إعدادات", "الإعدادات"}};
        for (String[] tab : tabs) {
            boolean selected = tab[0].equals(active);
            Button button = new Button(this);
            button.setText(tab[1]);
            button.setTextSize(13);
            button.setTypeface(Typeface.DEFAULT_BOLD);
            button.setAllCaps(false);
            button.setPadding(dp(8), dp(10), dp(8), dp(10));
            button.setMinHeight(dp(48));
            button.setSelected(selected);
            button.setTextColor(selected ? BG : MUTED);
            button.setBackground(selected
                    ? gradient(new int[]{LIME_LIGHT, GREEN},
                            GradientDrawable.Orientation.LEFT_RIGHT, dp(999), 0, 0)
                    : gradient(new int[]{Color.TRANSPARENT, Color.TRANSPARENT},
                            GradientDrawable.Orientation.LEFT_RIGHT, dp(999), 0, 0));
            // Plain label (no emoji read aloud) + current-page state.
            button.setContentDescription(tab[2]
                    + (selected ? "، الصفحة الحالية" : ""));
            addPressFeedback(button);
            final String key = tab[0];
            button.setOnClickListener(v -> {
                if (key.equals(active)) return;
                if ("live".equals(key)) showVoice();
                else if ("conversations".equals(key)) showConversations();
                else if ("settings".equals(key)) showSettings();
                else showChat();
            });
            nav.addView(button, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        }
        return nav;
    }

    private StateListDrawable pressable(int[] normal, int[] pressed,
            int radius, int strokeColor) {
        StateListDrawable states = new StateListDrawable();
        states.addState(new int[]{-android.R.attr.state_enabled},
                gradient(new int[]{SURFACE, SURFACE},
                        GradientDrawable.Orientation.TOP_BOTTOM,
                        radius, 0, 0));
        states.addState(new int[]{android.R.attr.state_pressed},
                gradient(pressed, GradientDrawable.Orientation.TOP_BOTTOM,
                        radius, strokeColor == 0 ? 0 : dp(1), strokeColor));
        states.addState(new int[]{},
                gradient(normal, GradientDrawable.Orientation.TOP_BOTTOM,
                        radius, strokeColor == 0 ? 0 : dp(1), strokeColor));
        return states;
    }

    private LinearLayout column() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        return layout;
    }

    private LinearLayout row(int gravity) {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.HORIZONTAL);
        layout.setGravity(gravity);
        return layout;
    }

    private View spacer(int width) {
        View view = new View(this);
        decorative(view);
        view.setLayoutParams(new LinearLayout.LayoutParams(width, dp(1)));
        return view;
    }

    private View divider() {
        View view = new View(this);
        decorative(view);
        view.setBackgroundColor(Color.TRANSPARENT);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1));
        params.setMargins(0, dp(6), 0, dp(6));
        view.setLayoutParams(params);
        return view;
    }

    private LinearLayout.LayoutParams match() {
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        p.setMargins(0, dp(8), 0, dp(8));
        return p;
    }

    private TextView text(String value, int size, int color, boolean bold) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(size);
        view.setTextColor(color);
        if (bold) view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setIncludeFontPadding(false);
        view.setLineSpacing(dp(3), 1.18f);
        view.setPadding(0, dp(5), 0, dp(5));
        return view;
    }

    private TextView pill(String value, int fg, int bg) {
        TextView view = text(value, 12, fg, true);
        view.setGravity(Gravity.CENTER);
        view.setSingleLine(true);
        view.setEllipsize(android.text.TextUtils.TruncateAt.END);
        view.setPadding(dp(6), dp(7), dp(6), dp(7));
        view.setBackgroundColor(Color.TRANSPARENT);
        return view;
    }

    private void stylePill(TextView view, String value, int fg, int bg) {
        view.setText(value);
        view.setTextColor(fg);
        view.setBackgroundColor(Color.TRANSPARENT);
    }

    /** Open section (formerly a card): plain content on the
     *  background, no card fill, border or shadow. */
    private LinearLayout card() {
        LinearLayout layout = column();
        layout.setPadding(dp(2), dp(16), dp(2), dp(16));
        layout.setBackgroundColor(Color.TRANSPARENT);
        layout.setElevation(0);
        return layout;
    }

    private LinearLayout sectionHeader(String icon, String title, String sub) {
        LinearLayout box = column();
        LinearLayout titleRow = row(Gravity.CENTER_VERTICAL);
        TextView iconView = text(icon, 17, GREEN, true);
        decorative(iconView);
        iconView.setGravity(Gravity.CENTER);
        iconView.setPadding(0, dp(7), 0, dp(7));
        iconView.setBackgroundColor(Color.TRANSPARENT);
        titleRow.addView(iconView, new LinearLayout.LayoutParams(dp(40), dp(40)));
        titleRow.addView(spacer(dp(10)));
        TextView titleView = text(title, 19, WHITE, true);
        heading(titleView);
        titleView.setPadding(0, 0, 0, 0);
        titleRow.addView(titleView, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        box.addView(titleRow);
        if (sub != null && !sub.isEmpty()) {
            TextView subView = text(sub, 14, MUTED, false);
            subView.setPadding(0, dp(6), 0, dp(2));
            box.addView(subView);
        }
        return box;
    }

    private LinearLayout topBar(String title, String sub,
            String backLabel, View.OnClickListener backAction) {
        LinearLayout box = column();
        LinearLayout titleRow = row(Gravity.CENTER_VERTICAL);
        TextView titleView = text(title, 29, WHITE, true);
        heading(titleView);
        titleView.setPadding(0, 0, 0, 0);
        titleRow.addView(titleView, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button back = secondaryButton("→ " + backLabel);
        back.setTextSize(13);
        back.setPadding(dp(14), dp(9), dp(14), dp(9));
        back.setOnClickListener(backAction);
        titleRow.addView(back);
        box.addView(titleRow);
        if (sub != null && !sub.isEmpty()) {
            box.addView(text(sub, 14, MUTED, false));
        }
        View accent = new View(this);
        accent.setBackgroundColor(Color.TRANSPARENT);
        LinearLayout.LayoutParams accentParams =
                new LinearLayout.LayoutParams(dp(64), dp(5));
        accentParams.setMargins(0, dp(4), 0, dp(8));
        box.addView(accent, accentParams);
        return box;
    }

    private LinearLayout listCard(String icon, String title, String sub) {
        LinearLayout item = row(Gravity.CENTER_VERTICAL);
        item.setPadding(dp(6), dp(15), dp(6), dp(15));
        item.setBackground(pressable(
                new int[]{Color.TRANSPARENT, Color.TRANSPARENT},
                new int[]{SURFACE, SURFACE}, dp(23), 0));
        item.setElevation(0);
        item.setClickable(true);
        item.setFocusable(true);
        addPressFeedback(item);
        TextView iconView = text(icon, 16, GREEN, true);
        decorative(iconView);
        iconView.setGravity(Gravity.CENTER);
        iconView.setPadding(0, dp(8), 0, dp(8));
        iconView.setBackgroundColor(Color.TRANSPARENT);
        item.addView(iconView, new LinearLayout.LayoutParams(dp(48), dp(48)));
        item.addView(spacer(dp(12)));
        LinearLayout labels = column();
        TextView titleView = text(title, 16, WHITE, true);
        titleView.setMaxLines(2);
        titleView.setEllipsize(android.text.TextUtils.TruncateAt.END);
        titleView.setPadding(0, 0, 0, 0);
        labels.addView(titleView);
        TextView subView = text(sub, 13, MUTED, false);
        subView.setMaxLines(2);
        subView.setEllipsize(android.text.TextUtils.TruncateAt.END);
        subView.setPadding(0, dp(2), 0, 0);
        labels.addView(subView);
        item.addView(labels, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        TextView chevron = text("‹", 24, FAINT, true);
        decorative(chevron);
        chevron.setPadding(dp(6), 0, dp(6), 0);
        item.addView(chevron);
        // One TalkBack stop per row with the full label, instead of
        // icon/title/sub/chevron as four separate stops. Callers
        // may override with a more specific description.
        decorative(titleView);
        decorative(subView);
        item.setContentDescription(title
                + (sub == null || sub.isEmpty() ? "" : "، " + sub));
        return item;
    }

    private LinearLayout stateCard(String icon, String title, String sub) {
        // Open empty / loading / error state: icon and text only,
        // no card fill, border or shadow. Errors read red.
        boolean error = "⚠️".equals(icon);
        LinearLayout box = card();
        box.setGravity(Gravity.CENTER_HORIZONTAL);
        box.setPadding(dp(22), dp(26), dp(22), dp(26));
        TextView iconView = text(icon, 30, error ? DANGER : GREEN, true);
        decorative(iconView);
        iconView.setGravity(Gravity.CENTER);
        iconView.setPadding(0, dp(14), 0, dp(14));
        iconView.setBackgroundColor(Color.TRANSPARENT);
        LinearLayout iconRow = row(Gravity.CENTER);
        iconRow.addView(iconView, new LinearLayout.LayoutParams(dp(68), dp(68)));
        box.addView(iconRow, match());
        TextView titleView = text(title, 18, WHITE, true);
        titleView.setGravity(Gravity.CENTER);
        box.addView(titleView, match());
        TextView subView = text(sub, 14, MUTED, false);
        subView.setGravity(Gravity.CENTER);
        box.addView(subView, match());
        return box;
    }

    private TextView avatarCircle(String name, int sizeDp) {
        String initial = name == null || name.trim().isEmpty()
                ? "X" : name.trim().substring(0, 1).toUpperCase(Locale.US);
        TextView view = text(initial, sizeDp / 2, Color.WHITE, true);
        view.setGravity(Gravity.CENTER);
        view.setPadding(0, 0, 0, 0);
        view.setBackground(gradient(new int[]{GREEN,
                LIME_LIGHT},
                GradientDrawable.Orientation.TL_BR, dp(999), 0, 0));
        view.setLayoutParams(new LinearLayout.LayoutParams(dp(sizeDp), dp(sizeDp)));
        return view;
    }

    private EditText input(String hint, int type) {
        EditText view = new EditText(this);
        view.setHint(hint);
        view.setHintTextColor(FAINT);
        view.setTextColor(WHITE);
        view.setTextSize(16);
        view.setInputType(type);
        view.setSingleLine(true);
        view.setPadding(dp(17), dp(15), dp(17), dp(15));
        view.setMinHeight(dp(56));
        view.setImportantForAutofill(
                View.IMPORTANT_FOR_AUTOFILL_AUTO);
        view.setImeOptions(view.getImeOptions()
                | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        view.setBackground(gradient(new int[]{SURFACE, SURFACE},
                GradientDrawable.Orientation.TOP_BOTTOM, dp(999), dp(1), BORDER_SOFT));
        view.setOnFocusChangeListener((v, hasFocus) -> view.setBackground(
                gradient(new int[]{hasFocus ? CARD : SURFACE, SURFACE},
                        GradientDrawable.Orientation.TOP_BOTTOM, dp(999),
                        dp(hasFocus ? 2 : 1), hasFocus ? CYAN : BORDER_SOFT)));
        return view;
    }

    /** Typing / status pill above the composer; hidden when empty. */
    private void setTyping(String value) {
        if (typing == null) return;
        typing.setText(value);
        boolean show = value != null && !value.trim().isEmpty();
        typing.setVisibility(show ? View.VISIBLE : View.GONE);
        if (cancelWaitButton != null) {
            cancelWaitButton.setVisibility(show && sending
                    ? View.VISIBLE : View.GONE);
        }
        // Announce phase changes only: the ticker rewrites this
        // every second with a new elapsed count, and a live region
        // would read every second aloud over the reply.
        if (!show) {
            lastTypingAnnounce = "";
        } else {
            String key = value.replaceAll("[0-9]+", "#");
            if (!key.equals(lastTypingAnnounce)) {
                lastTypingAnnounce = key;
                typing.announceForAccessibility(value);
            }
        }
        String phase = show && (value.contains("بيكتب")
                || value.contains("برفع") || value.contains("بفتح"))
                ? "blink" : "";
        if (!phase.equals(typingBlinkPhase)) {
            // Restarting the blink on every ticker second made it
            // jump instead of pulse; reduced motion never blinks.
            typingBlinkPhase = phase;
            typing.clearAnimation();
            if (!phase.isEmpty() && !reducedMotion) {
                AlphaAnimation blink = new AlphaAnimation(1f, 0.45f);
                blink.setDuration(650);
                blink.setRepeatCount(Animation.INFINITE);
                blink.setRepeatMode(Animation.REVERSE);
                typing.startAnimation(blink);
            }
        }
    }

    private boolean accessibilityControlEnabled() {
        try {
            String enabled = android.provider.Settings.Secure.getString(
                    getContentResolver(),
                    android.provider.Settings.Secure
                            .ENABLED_ACCESSIBILITY_SERVICES);
            return enabled != null && enabled.contains(
                    getPackageName() + "/" + ControlService.class.getName());
        } catch (Exception e) {
            return false;
        }
    }

    private void refreshSettings(TextView status) {
        if (status == null) return;
        boolean paired = Store.paired(this);
        boolean stopped = Store.stopped(this);
        boolean permission = accessibilityControlEnabled();
        String label = !paired ? "○ مش مقترن"
                : stopped ? "● مقترن — التحكم موقوف بإيدك"
                : permission ? "● مقترن — التحكم جاهز ✓"
                : "● مقترن — ناقص إذن التحكم من أندرويد";
        stylePill(status, label,
                paired && !stopped && permission ? GREEN
                        : paired ? AMBER : MUTED,
                paired && !stopped && permission ? GREEN_SOFT : CARD2);
    }

    /** Quiet round icon button for headers. */
    private Button iconButton(String glyph, String description) {
        Button view = roundButton(glyph, WHITE, SURFACE, 19);
        view.setContentDescription(description);
        return view;
    }

    private Button roundButton(String glyph, int fg, int bg, int size) {
        Button view = new Button(this);
        view.setText(glyph);
        view.setTextColor(fg);
        view.setTextSize(size);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setPadding(0, 0, 0, 0);
        view.setAllCaps(false);
        view.setMinWidth(dp(48));
        view.setMinHeight(dp(48));
        int pressed = bg == GREEN ? GREEN_DARK : CARD2;
        view.setBackground(pressable(new int[]{bg, bg},
                new int[]{pressed, pressed}, dp(999),
                bg == GREEN ? 0 : BORDER));
        addPressFeedback(view);
        return view;
    }

    /** Main action: blue pill, white text. */
    private Button primaryButton(String label) {
        Button view = new Button(this);
        view.setText(label);
        view.setTextColor(Color.WHITE);
        view.setTextSize(16);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setPadding(dp(20), dp(15), dp(20), dp(15));
        view.setMinHeight(dp(56));
        view.setImportantForAutofill(
                View.IMPORTANT_FOR_AUTOFILL_AUTO);
        view.setImeOptions(view.getImeOptions()
                | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        view.setAllCaps(false);
        view.setBackground(pressable(
                new int[]{LIME_LIGHT, GREEN},
                new int[]{GREEN_DARK, GREEN}, dp(999), 0));
        view.setElevation(dp(10));
        addPressFeedback(view);
        return view;
    }

    /** Quiet action: open text button, no fill or border. */
    private Button secondaryButton(String label) {
        Button view = new Button(this);
        view.setText(label);
        view.setTextColor(WHITE);
        view.setTextSize(15);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setPadding(dp(20), dp(14), dp(20), dp(14));
        view.setMinHeight(dp(54));
        view.setAllCaps(false);
        view.setBackground(pressable(
                new int[]{Color.TRANSPARENT, Color.TRANSPARENT},
                new int[]{SURFACE, SURFACE}, dp(999), 0));
        addPressFeedback(view);
        return view;
    }

    private Button dangerButton(String label) {
        Button view = secondaryButton(label);
        view.setTextColor(DANGER);
        view.setBackground(pressable(
                new int[]{Color.TRANSPARENT, Color.TRANSPARENT},
                new int[]{Color.rgb(69, 10, 10), Color.rgb(69, 10, 10)},
                dp(19), 0));
        return view;
    }

    private Button segmentButton(String label) {
        Button view = new Button(this);
        view.setText(label);
        view.setTextSize(15);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setPadding(dp(14), dp(11), dp(14), dp(11));
        view.setMinHeight(dp(48));
        view.setAllCaps(false);
        styleSegment(view, false);
        addPressFeedback(view);
        return view;
    }

    private void styleSegment(Button view, boolean selected) {
        // Selected state for TalkBack, not colour alone.
        view.setSelected(selected);
        view.setTextColor(selected ? Color.WHITE : MUTED);
        view.setElevation(0);
        view.setBackground(selected
                ? gradient(new int[]{LIME_LIGHT, GREEN},
                        GradientDrawable.Orientation.LEFT_RIGHT, dp(999), 0, 0)
                : gradient(new int[]{Color.TRANSPARENT, Color.TRANSPARENT},
                        GradientDrawable.Orientation.LEFT_RIGHT, dp(999), 0, 0));
    }

    private int dp(int value) {
        // Round, never truncate: dp(48) must really be a 48dp touch
        // target on fractional densities (Realme ~2.75x).
        float px = value * getResources().getDisplayMetrics().density;
        int rounded = Math.round(px);
        return value > 0 ? Math.max(1, rounded) : rounded;
    }

    /** TalkBack heading navigation (API 28+; older just reads text). */
    private void heading(TextView view) {
        if (Build.VERSION.SDK_INT >= 28) {
            view.setAccessibilityHeading(true);
        }
    }

    /** Purely visual view: keep it out of the accessibility tree. */
    private void decorative(View view) {
        if (view != null) {
            view.setImportantForAccessibility(
                    View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        }
    }

    private void toast(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }
}

