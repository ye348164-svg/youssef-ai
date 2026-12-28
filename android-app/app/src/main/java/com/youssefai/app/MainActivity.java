package com.youssefai.app;

import android.Manifest;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.MediaRecorder;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.animation.Animation;
import android.view.animation.AlphaAnimation;
import android.view.animation.AnimationSet;
import android.view.animation.ScaleAnimation;
import android.view.animation.TranslateAnimation;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.Locale;

/**
 * X AI native Android app (no WebView, no external libraries).
 * Visible identity is X AI; YE is the small owner mark. The package,
 * stored session/pairing keys and server URL stay as they were so an
 * upgrade keeps the account, pairing and saved conversations.
 * First launch: name + age -> guest account -> straight into chat.
 * Phone control / pairing lives in Settings, never the first screen.
 */
public class MainActivity extends Activity {
    static final String SERVER = "https://youssef-ai-production.up.railway.app";
    // X AI design tokens: near-black ink, quiet neutral surfaces, one
    // lime accent (the dot in the X. mark) used sparingly.
    private static final int BG = Color.rgb(10, 11, 13);
    private static final int SURFACE = Color.rgb(20, 22, 26);
    private static final int CARD = Color.rgb(27, 30, 36);
    private static final int BORDER = Color.rgb(38, 43, 51);
    private static final int GREEN = Color.rgb(163, 230, 53);
    private static final int WHITE = Color.rgb(245, 246, 247);
    private static final int MUTED = Color.rgb(154, 163, 175);

    private LinearLayout messages;
    private ScrollView chatScroll;
    private EditText chatInput;
    private TextView typing;
    private boolean sending;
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
    private TextToSpeech tts;
    private boolean ttsReady;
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

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        if (Store.session(this).isEmpty() || Store.name(this).isEmpty()) {
            showWelcome();
        } else if (!handleWakeIntent(getIntent())) {
            showChat();
        }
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
        ensureTts(() -> {
            Runnable next = () -> {
                if (!voiceMode || !liveConversation) return;
                if (command.isEmpty()) {
                    setVoiceStatus("سامعك… اتكلم");
                    ensureMicPermission("live");
                } else {
                    sendChatMessage(command, true);
                }
            };
            if (!ttsReady || tts == null) {
                setVoiceStatus("أهلًا عايز إيه؟ (صوت الرد مش متاح على الجهاز)");
                next.run();
                return;
            }
            tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                @Override public void onStart(String utteranceId) {
                    runOnUiThread(() -> setVoiceState("بيتكلم"));
                }
                @Override public void onDone(String utteranceId) {
                    runOnUiThread(next);
                }
                @Override public void onError(String utteranceId) {
                    runOnUiThread(next);
                }
            });
            tts.speak("أهلًا عايز إيه؟", TextToSpeech.QUEUE_FLUSH,
                    new Bundle(), "youssef-wake-greeting");
        });
    }

    // ------------------------------------------------------------- welcome
    private void showWelcome() {
        LinearLayout root = column();
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(28), dp(48), dp(28), dp(28));

        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        root.addView(icon, new LinearLayout.LayoutParams(dp(96), dp(96)));
        TextView wordmark = text("X AI", 36, WHITE, true);
        wordmark.setGravity(Gravity.CENTER);
        wordmark.setPadding(0, dp(10), 0, 0);
        root.addView(wordmark, match());
        TextView ownerMark = text("YE · علامة صاحب المشروع", 12, MUTED, false);
        ownerMark.setGravity(Gravity.CENTER);
        ownerMark.setPadding(0, 0, 0, dp(6));
        root.addView(ownerMark, match());
        TextView welcomeLine = text(
                "أهلًا بيك! قولي اسمك وسنك وندخل على الشات على طول.",
                16, MUTED, false);
        welcomeLine.setGravity(Gravity.CENTER);
        root.addView(welcomeLine, match());

        EditText name = input("اسمك إيه؟", InputType.TYPE_CLASS_TEXT);
        EditText age = input("سنك كام؟", InputType.TYPE_CLASS_NUMBER);
        root.addView(name, match());
        root.addView(age, match());

        Button start = primaryButton("ابدأ");
        root.addView(start, match());
        TextView error = text("", 14, Color.rgb(248, 113, 113), false);
        root.addView(error);

        start.setOnClickListener(v -> {
            String n = name.getText().toString().trim();
            int a;
            try { a = Integer.parseInt(age.getText().toString().trim()); }
            catch (Exception e) { a = 0; }
            if (n.length() < 2) { error.setText("اكتب اسمك الأول"); return; }
            if (a < 5 || a > 120) { error.setText("اكتب سن صحيح"); return; }
            final int ageValue = a;
            start.setEnabled(false);
            start.setText("لحظة… بنجهز حسابك");
            new Thread(() -> {
                try {
                    JSONObject body = new JSONObject().put("name", n).put("age", ageValue);
                    JSONObject reply = Api.post(SERVER, "/api/users/guest", body, "");
                    Store.saveSession(this, reply.getString("token"));
                    Store.saveProfile(this, reply.optString("display_name", n), ageValue);
                    Store.setServer(this, SERVER);
                    runOnUiThread(this::showChat);
                } catch (Exception e) {
                    runOnUiThread(() -> {
                        start.setEnabled(true);
                        start.setText("ابدأ");
                        error.setText("معرفناش نوصلك بالسيرفر: " + e.getMessage()
                                + "\nاتأكد من النت وحاول تاني.");
                    });
                }
            }).start();
        });

        root.addView(text("— أو ادخل بحسابك —", 16, MUTED, true));
        root.addView(text("لو انت صاحب المشروع، سجل بنفس إيميل المالك "
                + "وهتظهر لك لوحة المالك تشوف منها كل المستخدمين "
                + "ومحادثاتهم. غير المالك مش بيشوفها.", 14, MUTED, false));
        addAccountForms(root, error);
        root.addView(text("تنبيه خصوصية: إدارة خدمة X AI (صاحب "
                + "المشروع) قد تطلع على حسابك ومحادثاتك لأغراض التشغيل "
                + "والأمان والدعم، وكل اطلاع من الإدارة بيتسجل.",
                13, MUTED, false));

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
    }

    /** Two clear choices: «عندي حساب» (email+password) or «حساب جديد»
     *  (email+password+name+age). Used on welcome and in Settings. */
    private void addAccountForms(LinearLayout root, TextView error) {
        Button haveAccount = secondaryButton("عندي حساب");
        Button newAccount = secondaryButton("حساب جديد");
        root.addView(haveAccount, match());
        root.addView(newAccount, match());

        LinearLayout loginForm = column();
        EditText loginEmail = input("الإيميل", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS);
        EditText loginPassword = input("كلمة السر",
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        Button login = primaryButton("دخول");
        loginForm.addView(loginEmail, match());
        loginForm.addView(loginPassword, match());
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
        Button register = primaryButton("إنشاء حسابي والدخول");
        registerForm.addView(regEmail, match());
        registerForm.addView(regPassword, match());
        registerForm.addView(regName, match());
        registerForm.addView(regAge, match());
        registerForm.addView(register, match());
        registerForm.setVisibility(View.GONE);
        root.addView(registerForm, match());

        haveAccount.setOnClickListener(v -> {
            loginForm.setVisibility(View.VISIBLE);
            registerForm.setVisibility(View.GONE);
        });
        newAccount.setOnClickListener(v -> {
            registerForm.setVisibility(View.VISIBLE);
            loginForm.setVisibility(View.GONE);
        });
        login.setOnClickListener(v -> emailAuth("/api/users/login",
                loginEmail, loginPassword, null, null, error, login));
        register.setOnClickListener(v -> emailAuth("/api/users/register",
                regEmail, regPassword, regName, regAge, error, register));
    }

    /** Email register/login; owner email (OWNER_EMAILS) unlocks the panel. */
    private void emailAuth(String path, EditText emailField,
                           EditText passwordField, EditText nameField,
                           EditText ageField, TextView error,
                           Button button) {
        String email = emailField.getText().toString().trim().toLowerCase();
        String password = passwordField.getText().toString();
        if (!email.contains("@") || !email.contains(".")) {
            error.setText("اكتب إيميل صحيح"); return;
        }
        if (password.length() < 8) {
            error.setText("كلمة السر لازم 8 حروف على الأقل"); return;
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
        String label = button.getText().toString();
        button.setEnabled(false);
        button.setText("لحظة…");
        new Thread(() -> {
            try {
                JSONObject body = new JSONObject()
                        .put("username", email).put("password", password);
                if (!displayName.isEmpty()) {
                    body.put("display_name", displayName).put("age", ageFinal);
                }
                JSONObject reply = Api.post(SERVER, path, body, "");
                if (!reply.has("token")) {
                    runOnUiThread(() -> {
                        button.setEnabled(true); button.setText(label);
                        error.setText("اتعمل الحساب. افتح إيميلك ودوس رابط "
                                + "التأكيد، وبعدين سجل دخول.");
                    });
                    return;
                }
                Store.saveSession(this, reply.getString("token"));
                String display = reply.optString("display_name", "");
                if (display.isEmpty()) display = email.split("@")[0];
                Store.saveProfile(this, display,
                        reply.optInt("age", ageFinal > 0 ? ageFinal : Store.age(this)));
                Store.saveAccount(this, email, reply.optBoolean("is_owner", false));
                Store.setServer(this, SERVER);
                runOnUiThread(() -> {
                    toast(Store.isOwner(this)
                            ? "أهلًا بيك يا صاحب المشروع 👑"
                            : "تمام، سجلت دخول");
                    showChat();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    button.setEnabled(true); button.setText(label);
                    error.setText("ما نفعش: " + e.getMessage());
                });
            }
        }).start();
    }

    // ---------------------------------------------------------------- chat
    private void showChat() {
        LinearLayout root = column();
        root.setBackgroundColor(BG);

        // Clean horizontal header: X mark + one-line title on one side,
        // quiet round icon buttons on the other. The title never wraps
        // letter-by-letter because the buttons are fixed-size icons.
        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(dp(14), dp(10), dp(14), dp(10));
        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        header.addView(icon, new LinearLayout.LayoutParams(dp(38), dp(38)));
        LinearLayout titleBox = column();
        titleBox.setPadding(dp(10), 0, dp(10), 0);
        TextView title = text("X AI", 19, WHITE, true);
        title.setSingleLine(true);
        title.setPadding(0, 0, 0, 0);
        titleBox.addView(title);
        TextView subtitle = text("مساعدك الشخصي · YE", 12, MUTED, false);
        subtitle.setSingleLine(true);
        subtitle.setPadding(0, 0, 0, 0);
        titleBox.addView(subtitle);
        header.addView(titleBox, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button conversations = iconButton("☰", "المحادثات السابقة");
        conversations.setOnClickListener(v -> showConversations());
        header.addView(conversations,
                new LinearLayout.LayoutParams(dp(44), dp(44)));
        Button newChat = iconButton("＋", "محادثة جديدة");
        newChat.setOnClickListener(v -> {
            Store.setConversationId(this, 0);
            showChat();
        });
        LinearLayout.LayoutParams newParams =
                new LinearLayout.LayoutParams(dp(44), dp(44));
        newParams.setMargins(dp(6), 0, dp(6), 0);
        header.addView(newChat, newParams);
        Button settings = iconButton("⚙", "الإعدادات");
        settings.setOnClickListener(v -> showSettings());
        header.addView(settings, new LinearLayout.LayoutParams(dp(44), dp(44)));
        root.addView(header);
        View divider = new View(this);
        divider.setBackgroundColor(BORDER);
        root.addView(divider, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)));

        chatScroll = new ScrollView(this);
        messages = column();
        messages.setPadding(dp(14), dp(8), dp(14), dp(8));
        chatScroll.addView(messages);
        root.addView(chatScroll, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1));

        typing = text("المحادثة بتتحفظ تلقائيًا، مفيش زر حفظ.", 13, MUTED, false);
        typing.setPadding(dp(18), 0, dp(18), dp(4));
        root.addView(typing);

        attachmentPreview = new LinearLayout(this);
        attachmentPreview.setOrientation(LinearLayout.HORIZONTAL);
        attachmentPreview.setGravity(Gravity.CENTER_VERTICAL);
        attachmentPreview.setPadding(dp(14), dp(6), dp(14), dp(6));
        attachmentPreview.setVisibility(View.GONE);
        root.addView(attachmentPreview);
        refreshAttachmentPreview();

        // Simple bar: attachments + microphone + writing box + round send arrow.
        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(6), dp(5), dp(6), dp(5));
        GradientDrawable composerBg = new GradientDrawable();
        composerBg.setColor(SURFACE);
        composerBg.setCornerRadius(dp(28));
        composerBg.setStroke(dp(1), BORDER);
        bar.setBackground(composerBg);
        bar.setElevation(dp(6));
        LinearLayout.LayoutParams barParams = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        barParams.setMargins(dp(12), dp(6), dp(12), dp(14));
        bar.setLayoutParams(barParams);
        Button attach = new Button(this);
        attach.setText("+");
        attach.setTextColor(WHITE);
        attach.setTextSize(26);
        attach.setTypeface(Typeface.DEFAULT_BOLD);
        attach.setBackgroundColor(Color.TRANSPARENT);
        attach.setContentDescription("ارفع صورة أو ملف أو فيديو");
        attach.setOnClickListener(v -> pickAttachment());
        bar.addView(attach, new LinearLayout.LayoutParams(dp(46), dp(50)));
        Button mic = new Button(this);
        mic.setText("🎙");
        mic.setTextColor(WHITE);
        mic.setBackgroundColor(Color.TRANSPARENT);
        mic.setContentDescription("محادثة صوتية وتسجيل ريكورد");
        mic.setTextSize(20);
        mic.setOnClickListener(v -> showVoice());
        bar.addView(mic, new LinearLayout.LayoutParams(dp(46), dp(50)));
        chatInput = input("اسأل X AI…", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        chatInput.setSingleLine(false);
        chatInput.setMaxLines(4);
        chatInput.setBackgroundColor(Color.TRANSPARENT);
        LinearLayout.LayoutParams inputParams = new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1);
        inputParams.setMargins(dp(6), 0, dp(6), 0);
        bar.addView(chatInput, inputParams);
        Button send = new Button(this);
        send.setText("↑");
        send.setTextColor(BG);
        send.setTextSize(24);
        send.setTypeface(Typeface.DEFAULT_BOLD);
        send.setContentDescription("ابعت");
        GradientDrawable circle = new GradientDrawable();
        circle.setShape(GradientDrawable.OVAL);
        circle.setColor(WHITE);
        send.setBackground(circle);
        send.setOnClickListener(v -> sendMessage());
        bar.addView(send, new LinearLayout.LayoutParams(dp(50), dp(50)));
        root.addView(bar);

        setContentView(root);
        animateScreen(root);
        long savedConversation = Store.conversationId(this);
        if (savedConversation > 0) {
            loadConversationMessages(savedConversation);
        } else {
            addBubble("أهلًا " + Store.name(this) + "! أنا X AI. "
                    + "اسألني أي حاجة، أو اختار بداية سريعة:", false);
            addSuggestionChips();
        }
    }

    // ------------------------------------------- saved conversations (auto)
    private void showConversations() {
        voiceMode = false;
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setPadding(dp(20), dp(28), dp(20), dp(20));
        root.addView(text("المحادثات السابقة", 26, WHITE, true));
        root.addView(text("كل محادثة بتتحفظ تلقائيًا على السيرفر. دوس على أي محادثة عشان تفتحها وتكمل من مكان ما وقفت.", 15, MUTED, false));
        Button fresh = primaryButton("＋ محادثة جديدة");
        fresh.setOnClickListener(v -> {
            Store.setConversationId(this, 0);
            showChat();
        });
        root.addView(fresh, match());
        LinearLayout list = column();
        root.addView(list, match());
        TextView loading = text("بجيب محادثاتك…", 16, MUTED, false);
        list.addView(loading);
        Button back = secondaryButton("ارجع للشات");
        back.setOnClickListener(v -> showChat());
        root.addView(back, match());
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
        animateScreen(scroll);
        new Thread(() -> {
            try {
                JSONArray rows = Api.getArray(SERVER, "/api/conversations",
                        "Bearer " + Store.session(this));
                runOnUiThread(() -> {
                    list.removeAllViews();
                    if (rows.length() == 0) {
                        list.addView(text("لسه مفيش محادثات محفوظة. ابدأ محادثة جديدة وهتتحفظ لوحدها.", 16, MUTED, false));
                        return;
                    }
                    for (int i = 0; i < rows.length(); i++) {
                        JSONObject row = rows.optJSONObject(i);
                        if (row == null) continue;
                        long id = row.optLong("id", 0);
                        String title = row.optString("title", "محادثة");
                        if (title.trim().isEmpty()) title = "محادثة";
                        String when = row.optString("last_at", "");
                        Button item = secondaryButton(title + (when.isEmpty() ? "" : "\n" + when));
                        item.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
                        item.setOnClickListener(v -> {
                            Store.setConversationId(this, id);
                            showChat();
                        });
                        list.addView(item, match());
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    list.removeAllViews();
                    list.addView(text("معرفناش نجيب المحادثات: " + e.getMessage(), 16, MUTED, false));
                });
            }
        }).start();
    }

    private void loadConversationMessages(long conversationId) {
        typing.setText("بفتح محادثتك المحفوظة…");
        new Thread(() -> {
            try {
                JSONArray rows = Api.getArray(SERVER,
                        "/api/conversations/" + conversationId,
                        "Bearer " + Store.session(this));
                runOnUiThread(() -> {
                    typing.setText("المحادثة بتتحفظ تلقائيًا، مفيش زر حفظ.");
                    if (rows.length() == 0) {
                        addBubble("أهلًا " + Store.name(this) + "! كمّل من هنا.", false);
                        return;
                    }
                    for (int i = 0; i < rows.length(); i++) {
                        JSONObject row = rows.optJSONObject(i);
                        if (row == null) continue;
                        String content = row.optString("content", "");
                        if (!content.isEmpty()) {
                            addBubble(content, "user".equals(row.optString("role", "")));
                        }
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    typing.setText("");
                    addBubble("معرفناش نفتح المحادثة المحفوظة: " + e.getMessage(), false);
                });
            }
        }).start();
    }

    private void sendMessage() {
        String message = chatInput.getText().toString().trim();
        if ((message.isEmpty() && attachmentUri == null) || sending) return;
        chatInput.setText("");
        if (attachmentUri == null) {
            sendChatMessage(message, false);
            return;
        }
        Uri uri = attachmentUri;
        String name = attachmentName;
        String type = attachmentType;
        clearAttachment();
        sending = true;
        addBubble("📎 " + name + (message.isEmpty() ? "" : "\n" + message), true);
        typing.setText("برفع المرفق…");
        new Thread(() -> {
            File copy = null;
            try {
                copy = copyAttachmentToCache(uri, name);
                JSONObject uploaded = Api.uploadFile(SERVER, "/api/files/upload",
                        copy, type.isEmpty() ? "application/octet-stream" : type,
                        "Bearer " + Store.session(this));
                String note = uploaded.optString("message", "");
                String prompt = (message.isEmpty() ? "شوف المرفق ده وقولي عنه." : message)
                        + "\n\n[مرفق مرفوع: " + uploaded.optString("name", name)
                        + " | النوع: " + uploaded.optString("kind", "file")
                        + " | المسار: " + uploaded.optString("path", "")
                        + " | الحجم: " + uploaded.optLong("size", 0) + " بايت]"
                        + (note.isEmpty() ? "" : "\n" + note);
                runOnUiThread(() -> {
                    typing.setText("");
                    sending = false;
                    if (!note.isEmpty()) addBubble(note, false);
                    sendChatMessage(prompt, false, false);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    typing.setText("");
                    sending = false;
                    addBubble("معرفناش نرفع المرفق: " + e.getMessage(), false);
                });
            } finally {
                if (copy != null) copy.delete();
            }
        }).start();
    }

    private void pickAttachment() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{
                "image/*", "video/*", "audio/*", "application/pdf",
                "text/*", "application/msword",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/vnd.ms-excel",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "application/zip"});
        startActivityForResult(intent, PICK_ATTACHMENT);
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != PICK_ATTACHMENT || resultCode != RESULT_OK
                || data == null || data.getData() == null) return;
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
        refreshAttachmentPreview();
    }

    private void refreshAttachmentPreview() {
        if (attachmentPreview == null) return;
        attachmentPreview.removeAllViews();
        if (attachmentUri == null) {
            attachmentPreview.setVisibility(View.GONE);
            return;
        }
        attachmentPreview.setVisibility(View.VISIBLE);
        if (attachmentType.startsWith("image/")) {
            ImageView thumb = new ImageView(this);
            thumb.setScaleType(ImageView.ScaleType.CENTER_CROP);
            try (InputStream in = getContentResolver().openInputStream(attachmentUri)) {
                BitmapFactory.Options options = new BitmapFactory.Options();
                options.inSampleSize = 8;
                Bitmap bitmap = BitmapFactory.decodeStream(in, null, options);
                if (bitmap != null) thumb.setImageBitmap(bitmap);
            } catch (Exception ignored) {}
            attachmentPreview.addView(thumb,
                    new LinearLayout.LayoutParams(dp(54), dp(54)));
        }
        String icon = attachmentType.startsWith("video/") ? "🎬 "
                : attachmentType.startsWith("image/") ? "🖼 " : "📎 ";
        String size = attachmentSize > 0
                ? " • " + String.format(Locale.US, "%.1f MB",
                        attachmentSize / 1024.0 / 1024.0) : "";
        TextView label = text(icon + attachmentName + size, 15, WHITE, false);
        attachmentPreview.addView(label, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button remove = secondaryButton("✕");
        remove.setContentDescription("شيل المرفق");
        remove.setOnClickListener(v -> clearAttachment());
        attachmentPreview.addView(remove,
                new LinearLayout.LayoutParams(dp(48), dp(48)));
    }

    private void clearAttachment() {
        attachmentUri = null;
        attachmentName = "";
        attachmentType = "";
        attachmentSize = 0;
        refreshAttachmentPreview();
    }

    private File copyAttachmentToCache(Uri uri, String name) throws Exception {
        String safe = name.replaceAll("[^A-Za-z0-9._-]+", "_");
        if (safe.isEmpty()) safe = "attachment";
        File copy = new File(getCacheDir(), "upload-" + safe);
        long total = 0;
        try (InputStream in = getContentResolver().openInputStream(uri);
             FileOutputStream out = new FileOutputStream(copy)) {
            if (in == null) throw new IllegalStateException("معرفناش نفتح الملف");
            byte[] buffer = new byte[8192];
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
        return copy;
    }

    private void sendChatMessage(String message, boolean speakReply) {
        sendChatMessage(message, speakReply, true);
    }

    private void sendChatMessage(String message, boolean speakReply,
                                 boolean showUserBubble) {
        if (message.isEmpty() || sending) return;
        sending = true;
        if (!voiceMode && showUserBubble) addBubble(message, true);
        if (needsPhoneControl(message) && !Store.paired(this)) {
            // Permission is asked only when a request actually needs it.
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
                chatScroll.post(() -> chatScroll.fullScroll(View.FOCUS_DOWN));
            }
            sending = false;
            return;
        }
        if (voiceMode) setVoiceStatus("X AI بيفكر…");
        else typing.setText("X AI بيكتب…");
        new Handler(Looper.getMainLooper()).postDelayed(() -> {
            if (!sending) return;
            if (voiceMode) setVoiceStatus("استنى شوية، لسه بيفكر…");
            else if (typing != null) typing.setText("استنى شوية، لسه بيكتب…");
        }, 6000);
        new Thread(() -> {
            try {
                JSONObject body = new JSONObject().put("message", message);
                long cid = Store.conversationId(this);
                if (cid > 0) body.put("conversation_id", cid);
                JSONObject reply = Api.post(SERVER, "/api/chat", body,
                        "Bearer " + Store.session(this));
                Store.setConversationId(this, reply.optLong("conversation_id", cid));
                String answer = reply.optString("answer", "");
                String notice = reply.optString("notice", "");
                runOnUiThread(() -> {
                    String shown = answer.isEmpty() ? "السيرفر ما ردش بنص." : answer;
                    if (voiceMode) {
                        setVoiceStatus(shown);
                        if (speakReply) speak(shown, liveConversation);
                    } else {
                        typing.setText("");
                        addBubble(shown, false);
                        if (!notice.isEmpty()) addBubble(notice, false);
                    }
                    sending = false;
                });
            } catch (Exception e) {
                // Honest server message (e.g. intelligence not enabled yet).
                runOnUiThread(() -> {
                    if (voiceMode) {
                        setVoiceStatus(e.getMessage());
                        if (speakReply) speak(e.getMessage(), false);
                    } else {
                        typing.setText("");
                        addBubble(e.getMessage(), false);
                    }
                    sending = false;
                });
            }
        }).start();
    }

    /** Requests that act on the phone itself need pairing + permission. */
    private boolean needsPhoneControl(String message) {
        String m = message.toLowerCase();
        String[] hints = {"افتح", "شغل", "شغّل", "ابعت", "أبعت", "واتساب", "تيك توك",
                "tiktok", "whatsapp", "efootball", "اي فوتبول", "على تليفوني",
                "في تليفوني", "تحكم في", "اقفل التطبيق", "دوس على"};
        for (String hint : hints) if (m.contains(hint)) return true;
        return false;
    }

    private void addBubble(String value, boolean mine) {
        // Assistant replies are plain text with a small X AI label (the
        // quiet pattern of strong chat apps); the person's own message
        // sits in one soft surface pill. No coloured slabs.
        LinearLayout wrap = column();
        if (!mine) {
            TextView who = text("X AI", 11, MUTED, true);
            who.setPadding(dp(2), dp(8), dp(2), 0);
            wrap.addView(who);
        }
        TextView bubble = text(value, 16, WHITE, false);
        bubble.setLineSpacing(dp(3), 1.12f);
        bubble.setMaxWidth((int) (getResources().getDisplayMetrics().widthPixels * 0.86f));
        if (mine) {
            bubble.setPadding(dp(16), dp(11), dp(16), dp(11));
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(CARD);
            bg.setCornerRadius(dp(22));
            bg.setStroke(dp(1), BORDER);
            bubble.setBackground(bg);
        } else {
            bubble.setPadding(dp(2), dp(2), dp(2), dp(6));
        }
        wrap.addView(bubble);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        params.gravity = mine ? Gravity.START : Gravity.END;
        params.setMargins(dp(4), dp(4), dp(4), dp(4));
        messages.addView(wrap, params);
        AnimationSet enter = new AnimationSet(true);
        enter.addAnimation(new AlphaAnimation(0f, 1f));
        enter.addAnimation(new TranslateAnimation(0, 0, dp(10), 0));
        enter.setDuration(240);
        wrap.startAnimation(enter);
        chatScroll.post(() -> chatScroll.fullScroll(View.FOCUS_DOWN));
    }

    /** Quick starters under the greeting; tapping one sends it. */
    private void addSuggestionChips() {
        String[] starters = {
                "اشرح لي حاجة صعبة ببساطة",
                "اعمل لي لعبة صغيرة",
                "اكتب لي قصة قصيرة",
                "ساعدني أذاكر",
        };
        LinearLayout chips = column();
        for (String starter : starters) {
            Button chip = secondaryButton(starter);
            chip.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
            chip.setOnClickListener(v -> {
                messages.removeView(chips);
                sendChatMessage(starter, false);
            });
            chips.addView(chip, match());
        }
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        params.setMargins(dp(4), dp(6), dp(4), dp(6));
        messages.addView(chips, params);
    }

    // --------------------------------------------------------------- voice
    private void showVoice() { showVoice(true); }

    private void showVoice(boolean autoListen) {
        WakeWordService.pause(this);
        voiceMode = true;
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(24), dp(30), dp(24), dp(24));

        root.addView(text("X AI لايف", 26, WHITE, true));

        // One simple pulsing circle, like a live voice call.
        voiceCircle = text("X.", 52, WHITE, true);
        voiceCircle.setGravity(Gravity.CENTER);
        GradientDrawable circleBg = new GradientDrawable();
        circleBg.setShape(GradientDrawable.OVAL);
        circleBg.setColor(SURFACE);
        circleBg.setStroke(dp(2), GREEN);
        voiceCircle.setBackground(circleBg);
        LinearLayout.LayoutParams circleParams =
                new LinearLayout.LayoutParams(dp(190), dp(190));
        circleParams.setMargins(0, dp(28), 0, dp(18));
        root.addView(voiceCircle, circleParams);
        pulseVoiceCircle(1400);

        voiceState = text("جاهز", 24, WHITE, true);
        voiceState.setGravity(Gravity.CENTER);
        root.addView(voiceState, match());
        voiceStatus = text("اتكلم على طول، أنا سامعك.", 17, MUTED, false);
        voiceStatus.setGravity(Gravity.CENTER);
        root.addView(voiceStatus, match());
        voiceTranscript = text("", 18, WHITE, false);
        voiceTranscript.setGravity(Gravity.CENTER);
        root.addView(voiceTranscript, match());

        voiceTalkButton = primaryButton("🎙 اتكلم لايف");
        voiceTalkButton.setOnClickListener(v -> {
            if (listening) stopListening();
            else {
                liveConversation = true;
                ensureMicPermission("live");
            }
        });
        root.addView(voiceTalkButton, match());

        voiceMuteButton = secondaryButton(muted ? "🔊 شغل صوت الرد" : "🔇 اكتم صوت الرد");
        voiceMuteButton.setOnClickListener(v -> {
            muted = !muted;
            if (muted && tts != null) tts.stop();
            voiceMuteButton.setText(muted ? "🔊 شغل صوت الرد" : "🔇 اكتم صوت الرد");
            setVoiceStatus(muted ? "صوت الرد مكتوم، الرد هيظهر مكتوب."
                    : "صوت الرد شغال.");
        });
        root.addView(voiceMuteButton, match());

        voiceRecordButton = secondaryButton("⏺ سجل ريكورد");
        voiceRecordButton.setOnClickListener(v -> {
            if (recording) stopRecordingAndSend();
            else ensureMicPermission("record");
        });
        root.addView(voiceRecordButton, match());

        Button end = secondaryButton("إنهاء");
        end.setOnClickListener(v -> {
            stopVoice();
            voiceMode = false;
            WakeWordService.resume(this);
            showChat();
        });
        root.addView(end, match());

        setContentView(root);
        animateScreen(root);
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

    private void pulseVoiceCircle(long durationMs) {
        if (voiceCircle == null) return;
        voiceCircle.clearAnimation();
        ScaleAnimation pulse = new ScaleAnimation(
                1.0f, 1.08f, 1.0f, 1.08f,
                Animation.RELATIVE_TO_SELF, 0.5f,
                Animation.RELATIVE_TO_SELF, 0.5f);
        pulse.setDuration(durationMs);
        pulse.setRepeatCount(Animation.INFINITE);
        pulse.setRepeatMode(Animation.REVERSE);
        voiceCircle.startAnimation(pulse);
    }

    private void setVoiceState(String state) {
        if (voiceState != null) voiceState.setText(state);
        if ("بيسمع".equals(state)) pulseVoiceCircle(700);
        else if ("بيفكر".equals(state)) pulseVoiceCircle(450);
        else if ("بيتكلم".equals(state)) pulseVoiceCircle(900);
        else pulseVoiceCircle(1400);
    }

    private void ensureMicPermission(String action) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED) {
            if ("record".equals(action)) startRecording();
            else if ("wake".equals(action)) startWakeWord();
            else startListening();
            return;
        }
        pendingVoiceAction = action;
        if ("wake".equals(action) && Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO,
                    Manifest.permission.POST_NOTIFICATIONS}, MIC_PERMISSION);
        } else {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},
                    MIC_PERMISSION);
        }
    }

    private void startWakeWord() {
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
        if (requestCode != MIC_PERMISSION) return;
        boolean granted = grantResults.length > 0
                && grantResults[0] == PackageManager.PERMISSION_GRANTED;
        if (!granted) {
            if ("wake".equals(pendingVoiceAction)) {
                Store.setWakeWordEnabled(this, false);
                toast("من غير إذن المايك كلمة التنبيه مش هتشتغل");
            } else {
                setVoiceStatus("من غير إذن المايك مش هقدر أسمعك أو أسجل. "
                        + "دوس الزر تاني ووافق لما أندرويد يسألك.");
            }
            liveConversation = false;
            pendingVoiceAction = "";
            return;
        }
        if ("record".equals(pendingVoiceAction)) startRecording();
        else if ("wake".equals(pendingVoiceAction)) startWakeWord();
        else if ("live".equals(pendingVoiceAction)) startListening();
        pendingVoiceAction = "";
    }

    private void startListening() {
        if (!voiceMode || listening || sending || recording) return;
        WakeWordService.pause(this);
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            setVoiceStatus("التعرف على الصوت مش متاح على الجهاز ده. "
                    + "استخدم تسجيل الريكورد بدل الكلام اللايف.");
            liveConversation = false;
            return;
        }
        if (tts != null) tts.stop();
        if (recognizer == null) {
            recognizer = SpeechRecognizer.createSpeechRecognizer(this);
            recognizer.setRecognitionListener(new RecognitionListener() {
                @Override public void onReadyForSpeech(Bundle params) {
                    setVoiceStatus("سامعك… اتكلم");
                }
                @Override public void onBeginningOfSpeech() {
                    setVoiceStatus("سامعك…");
                }
                @Override public void onRmsChanged(float rmsdB) {}
                @Override public void onBufferReceived(byte[] buffer) {}
                @Override public void onEndOfSpeech() {
                    listening = false;
                    updateVoiceButtons();
                    setVoiceStatus("بحول كلامك لنص…");
                }
                @Override public void onError(int error) {
                    listening = false;
                    updateVoiceButtons();
                    if (error == SpeechRecognizer.ERROR_NO_MATCH
                            || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
                        setVoiceStatus("ما سمعتش كلام واضح. دوس «اتكلم لايف» وحاول تاني.");
                    } else if (error == SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS) {
                        setVoiceStatus("إذن المايك مش مفعّل. دوس «اتكلم لايف» ووافق على الإذن.");
                    } else if (error == SpeechRecognizer.ERROR_RECOGNIZER_BUSY) {
                        setVoiceStatus("المايك مشغول لحظة. استنى ثانية وحاول تاني.");
                    } else {
                        setVoiceStatus("التعرف على الصوت وقف (خطأ " + error
                                + "). جرب تاني أو سجل ريكورد.");
                    }
                    liveConversation = false;
                }
                @Override public void onResults(Bundle results) {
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
                    voiceTranscript.setText("انت: " + message);
                    sendChatMessage(message, true);
                }
                @Override public void onPartialResults(Bundle partialResults) {
                    ArrayList<String> heard = partialResults.getStringArrayList(
                            SpeechRecognizer.RESULTS_RECOGNITION);
                    if (heard != null && !heard.isEmpty()) {
                        voiceTranscript.setText("انت: " + heard.get(0));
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
        setVoiceStatus("سامعك… اتكلم");
        recognizer.startListening(intent);
    }

    private void stopListening() {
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
        if (tts != null) tts.stop();
        try {
            recordFile = new File(getCacheDir(), "voice-note.m4a");
            recorder = Build.VERSION.SDK_INT >= 31
                    ? new MediaRecorder(this) : new MediaRecorder();
            recorder.setAudioSource(MediaRecorder.AudioSource.MIC);
            recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
            recorder.setAudioSamplingRate(44100);
            recorder.setAudioEncodingBitRate(96000);
            recorder.setOutputFile(recordFile.getAbsolutePath());
            recorder.prepare();
            recorder.start();
            recording = true;
            updateVoiceButtons();
            setVoiceStatus("بسجل ريكورد… دوس «وقف وابعت الريكورد» لما تخلص.");
        } catch (Exception e) {
            recording = false;
            releaseRecorder();
            setVoiceStatus("معرفناش نبدأ التسجيل: " + e.getMessage());
        }
    }

    private void stopRecordingAndSend() {
        if (!recording || recorder == null) return;
        try {
            recorder.stop();
        } catch (Exception e) {
            recording = false;
            releaseRecorder();
            updateVoiceButtons();
            setVoiceStatus("التسجيل كان قصير أو فاضي. جرب تسجل تاني.");
            return;
        }
        recording = false;
        releaseRecorder();
        updateVoiceButtons();
        if (recordFile == null || !recordFile.isFile() || recordFile.length() == 0) {
            setVoiceStatus("التسجيل طلع فاضي. جرب تاني.");
            return;
        }
        setVoiceStatus("ببعت الريكورد للسيرفر عشان يتفرغ…");
        sending = true;
        new Thread(() -> {
            try {
                JSONObject reply = Api.uploadAudio(SERVER,
                        "/api/voice/transcribe?language=ar", recordFile,
                        "audio/mp4", "Bearer " + Store.session(this));
                String message = reply.optString("text", "").trim();
                runOnUiThread(() -> {
                    sending = false;
                    if (message.isEmpty()) {
                        setVoiceStatus("السيرفر ما طلعش كلام واضح من الريكورد.");
                        return;
                    }
                    voiceTranscript.setText("انت: " + message);
                    sendChatMessage(message, true);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    sending = false;
                    setVoiceStatus("معرفناش نفرغ الريكورد: " + e.getMessage());
                });
            }
        }).start();
    }

    private void releaseRecorder() {
        if (recorder != null) {
            try { recorder.release(); } catch (Exception ignored) {}
            recorder = null;
        }
    }

    private void speak(String value, boolean continueLive) {
        if (muted || value == null || value.trim().isEmpty()) {
            if (continueLive && liveConversation) maybeListenAgain();
            return;
        }
        ensureTts(() -> {
            if (!ttsReady || tts == null) {
                setVoiceStatus(value + "\n\n(صوت الرد مش متاح على الجهاز، فالرد مكتوب بس.)");
                return;
            }
            tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                @Override public void onStart(String utteranceId) {
                    runOnUiThread(() -> setVoiceStatus("X AI بيرد…"));
                }
                @Override public void onDone(String utteranceId) {
                    runOnUiThread(() -> {
                        if (continueLive && liveConversation && voiceMode) {
                            setVoiceStatus("دورك، سامعك…");
                            maybeListenAgain();
                        }
                    });
                }
                @Override public void onError(String utteranceId) {
                    runOnUiThread(() -> setVoiceStatus(
                            "معرفناش ننطق الرد، بس هو مكتوب قدامك."));
                }
            });
            Bundle params = new Bundle();
            tts.speak(spokenArabic(value), TextToSpeech.QUEUE_FLUSH, params,
                    "youssef-reply");
        });
    }

    /** Make written Arabic easier for an Egyptian TTS voice to say. */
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
        new Handler(Looper.getMainLooper()).postDelayed(() -> {
            if (voiceMode && liveConversation && !muted && !sending) startListening();
        }, 450);
    }

    private void ensureTts(Runnable ready) {
        if (tts != null) {
            ready.run();
            return;
        }
        tts = new TextToSpeech(this, status -> {
            ttsReady = status == TextToSpeech.SUCCESS;
            if (ttsReady) {
                int result = tts.setLanguage(new Locale("ar", "EG"));
                if (result == TextToSpeech.LANG_MISSING_DATA
                        || result == TextToSpeech.LANG_NOT_SUPPORTED) {
                    result = tts.setLanguage(new Locale("ar"));
                }
                ttsReady = result != TextToSpeech.LANG_MISSING_DATA
                        && result != TextToSpeech.LANG_NOT_SUPPORTED;
                try {
                    android.speech.tts.Voice best = null;
                    for (android.speech.tts.Voice voice : tts.getVoices()) {
                        Locale loc = voice.getLocale();
                        if (loc != null && "ar".equals(loc.getLanguage())) {
                            if ("EG".equals(loc.getCountry())) { best = voice; break; }
                            if (best == null) best = voice;
                        }
                    }
                    if (best != null) tts.setVoice(best);
                } catch (Exception ignored) {}
                tts.setSpeechRate(0.96f);
                tts.setPitch(1.0f);
            }
            runOnUiThread(ready);
        });
    }

    private void stopVoice() {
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
        if (tts != null) tts.stop();
        updateVoiceButtons();
        setVoiceStatus("وقفنا الصوت. دوس «اتكلم لايف» أو «سجل ريكورد» لما تحب.");
    }

    private void updateVoiceButtons() {
        if (voiceTalkButton != null) {
            voiceTalkButton.setText(listening ? "⏹ وقف الاستماع" : "🎙 اتكلم لايف");
        }
        if (voiceRecordButton != null) {
            voiceRecordButton.setText(recording
                    ? "⏹ وقف وابعت الريكورد" : "⏺ سجل ريكورد");
        }
    }

    private void setVoiceStatus(String value) {
        if (voiceStatus != null) voiceStatus.setText(value);
        String v = value == null ? "" : value;
        if (v.contains("سامعك") || v.contains("دورك")) setVoiceState("بيسمع");
        else if (v.contains("بيفكر") || v.contains("بحول كلامك")
                || v.contains("ببعت الريكورد")) setVoiceState("بيفكر");
        else if (v.contains("بيرد")) setVoiceState("بيتكلم");
        else if (voiceMode) setVoiceState("جاهز");
    }

    @Override protected void onPause() {
        super.onPause();
        if (voiceMode) stopVoice();
        // Back to listening for «إكس ايه آي» from any other app.
        WakeWordService.resume(this);
    }

    @Override protected void onDestroy() {
        if (recognizer != null) recognizer.destroy();
        if (tts != null) {
            tts.stop();
            tts.shutdown();
        }
        releaseRecorder();
        super.onDestroy();
    }

    // ------------------------------------------------------------ settings
    // Key card replaces the old single /api/settings/groq-key field.
    private void showSettings() {
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setPadding(dp(20), dp(20), dp(20), dp(20));
        root.addView(text("الإعدادات", 24, WHITE, true));
        root.addView(text("الاسم: " + Store.name(this) + "  •  السن: " + Store.age(this),
                16, MUTED, false));

        // ---- حسابي: الدخول بالإيميل + لوحة المالك لصاحب الإيميل بس ----
        root.addView(text("حسابي — الدخول بالإيميل", 19, WHITE, true));
        TextView accountLine = text(Store.email(this).isEmpty()
                ? "انت داخل كضيف. سجل بإيميلك عشان حسابك يبقى ثابت، "
                  + "ولو إيميلك هو إيميل المالك هتظهر لك لوحة المالك."
                : "الإيميل: " + Store.email(this)
                  + (Store.isOwner(this) ? "  👑 صاحب المشروع" : ""),
                15, MUTED, false);
        root.addView(accountLine);
        TextView accError = text("", 14, Color.rgb(248, 113, 113), false);
        addAccountForms(root, accError);
        root.addView(accError);
        Button ownerPanel = secondaryButton("👑 لوحة المالك — كل المستخدمين والمحادثات");
        ownerPanel.setVisibility(Store.isOwner(this) ? View.VISIBLE : View.GONE);
        ownerPanel.setOnClickListener(v -> showOwnerPanel());
        root.addView(ownerPanel, match());
        root.addView(text("تنبيه خصوصية: إدارة خدمة X AI (صاحب "
                + "المشروع) قد تطلع على الحسابات والمحادثات لأغراض "
                + "التشغيل والأمان والدعم، وكل اطلاع بيتسجل.",
                13, MUTED, false));
        // Refresh owner flag from the server (never trusted from the phone).
        new Thread(() -> {
            try {
                JSONObject me = Api.get(SERVER, "/api/users/me",
                        "Bearer " + Store.session(this));
                String mail = me.optString("email", "");
                if (mail.isEmpty() && me.optString("username", "").contains("@"))
                    mail = me.optString("username");
                final boolean owner = me.optBoolean("is_owner", false);
                final String mailFinal = mail;
                if (!mail.isEmpty() || owner) Store.saveAccount(this, mail, owner);
                runOnUiThread(() -> {
                    ownerPanel.setVisibility(owner ? View.VISIBLE : View.GONE);
                    if (!mailFinal.isEmpty()) accountLine.setText("الإيميل: " + mailFinal
                            + (owner ? "  👑 صاحب المشروع" : ""));
                });
            } catch (Exception ignored) {}
        }).start();

        root.addView(text("المفاتيح المتاحة (اختياري) — مفتاح Groq (اختياري) وغيره", 19, WHITE, true));
        root.addView(text("كل خانة زي كلمة السر: الصق المفتاح واحفظ، وهيتحفظ "
                + "مشفر على السيرفر لحسابك ومش هيظهر تاني. من غير أي مفتاح "
                + "الذكاء المجاني شغال برضه.", 15, MUTED, false));
        String[][] keyFields = {
            {"groq", "مفتاح Groq", "ذكاء أسرع وتفريغ ريكورد"},
            {"openrouter", "مفتاح OpenRouter", "نماذج مجانية احتياطية"},
            {"gemini", "مفتاح Gemini", "ذكاء Google بحدود مجانية"},
            {"magic_hour", "مفتاح Magic Hour", "فيديو سينمائي وأنمي بحدود مجانية"},
            {"supabase_url", "رابط Supabase", "https://...supabase.co"},
            {"supabase_publishable", "مفتاح Supabase العام", "Publishable key"},
            {"supabase_secret", "مفتاح Supabase السري", "Secret key — للسيرفر بس"},
        };
        java.util.Map<String, TextView> keyStatus = new java.util.HashMap<>();
        for (String[] field : keyFields) {
            String provider = field[0];
            root.addView(text(field[1], 16, WHITE, true));
            root.addView(text(field[2], 13, MUTED, false));
            EditText keyInput = input("الصق " + field[1] + " هنا",
                    InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
            root.addView(keyInput, match());
            TextView statusLine = text("الحالة: …", 14, MUTED, false);
            keyStatus.put(provider, statusLine);
            Button save = secondaryButton("حفظ " + field[1]);
            save.setOnClickListener(v -> {
                String value = keyInput.getText().toString().trim();
                if (value.isEmpty()) { toast("الصق المفتاح الأول"); return; }
                save.setEnabled(false);
                new Thread(() -> {
                    try {
                        JSONObject body = new JSONObject()
                                .put("provider", provider).put("key", value);
                        Api.post(SERVER, "/api/settings/keys-card", body,
                                "Bearer " + Store.session(this));
                        runOnUiThread(() -> {
                            keyInput.setText("");
                            statusLine.setText("الحالة: محفوظ ✓");
                            save.setEnabled(true);
                            toast("اتحفظ واشتغل");
                        });
                    } catch (Exception e) {
                        runOnUiThread(() -> {
                            statusLine.setText("الحالة: ما اتحفظش");
                            save.setEnabled(true);
                            toast("الحفظ فشل: " + e.getMessage());
                        });
                    }
                }).start();
            });
            root.addView(save, match());
            root.addView(statusLine);
        }
        new Thread(() -> {
            try {
                JSONObject reply = Api.get(SERVER, "/api/settings/keys-card",
                        "Bearer " + Store.session(this));
                org.json.JSONArray fields = reply.optJSONArray("fields");
                runOnUiThread(() -> {
                    if (fields == null) return;
                    for (int i = 0; i < fields.length(); i++) {
                        JSONObject f = fields.optJSONObject(i);
                        if (f == null) continue;
                        TextView line = keyStatus.get(f.optString("provider"));
                        if (line != null) line.setText(f.optBoolean("saved", false)
                                ? "الحالة: محفوظ ✓" : "الحالة: مش محفوظ");
                    }
                });
            } catch (Exception ignored) {
                runOnUiThread(() -> {
                    for (TextView line : keyStatus.values())
                        line.setText("الحالة: مش معروفة دلوقتي");
                });
            }
        }).start();

        root.addView(text("كلمة التنبيه — «إكس ايه آي»", 19, WHITE, true));
        root.addView(text("اختياري ومقفول لحد ما تشغله بنفسك: لو شغلته، "
                + "التطبيق هيسمع بالمايك طول الوقت عشان لما تقول "
                + "«إكس ايه آي» (أو الاسم القديم «يوسف ايه آي») من أي مكان يفتح اللايف ويرد "
                + "«أهلًا عايز إيه؟» وبعدها يسمع طلبك وينفذه. "
                + "هيظهر إشعار ثابت طول ما هو شغال وتقدر توقفه منه أو "
                + "من هنا في أي وقت. تنبيه: الاستماع المستمر بيستهلك "
                + "بطارية وبيانات، والتعرف على الصوت بتاع أندرويد ممكن "
                + "يعالج الصوت حسب قواعد خدمة الصوت في جهازك، وأندرويد "
                + "ممكن يوقف الخدمة لوحده لتوفير البطارية أو لو تطبيق "
                + "تاني احتاج المايك، وساعتها شغلها من هنا تاني.",
                15, MUTED, false));
        TextView wakeStatus = text("", 15, MUTED, false);
        Button wakeToggle = primaryButton("");
        Runnable refreshWake = () -> {
            boolean on = Store.wakeWordEnabled(this);
            wakeToggle.setText(on ? "إيقاف كلمة التنبيه"
                    : "تشغيل كلمة التنبيه «إكس ايه آي»");
            wakeStatus.setText(on
                    ? "الحالة: شغالة — قول «إكس ايه آي» من أي مكان"
                    : "الحالة: مقفولة — المايك مش بيسمع في الخلفية");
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
            new Handler(Looper.getMainLooper()).postDelayed(refreshWake, 900);
        });
        root.addView(wakeToggle, match());
        root.addView(wakeStatus);
        refreshWake.run();

        root.addView(text("التحكم في التليفون", 19, WHITE, true));
        root.addView(text("اختياري: اقرن تليفونك عشان X AI يفتح تطبيقات "
                + "ويكتب بإذنك. تقدر توقفه أو تلغي الإقران في أي وقت، "
                + "وإرسال أي رسالة محتاج تأكيدك الأول.", 15, MUTED, false));
        Button createPairing = primaryButton("إنشاء رمز إقران");
        root.addView(createPairing, match());
        TextView pairingCode = text("", 42, GREEN, true);
        pairingCode.setGravity(Gravity.CENTER);
        pairingCode.setVisibility(View.GONE);
        root.addView(pairingCode, match());
        TextView pairingExpiry = text("", 15, MUTED, false);
        pairingExpiry.setGravity(Gravity.CENTER);
        pairingExpiry.setVisibility(View.GONE);
        root.addView(pairingExpiry, match());
        Button copyPairing = secondaryButton("نسخ الرمز");
        copyPairing.setVisibility(View.GONE);
        root.addView(copyPairing, match());
        EditText code = input("رمز الإقران (6 أرقام)",
                InputType.TYPE_CLASS_NUMBER);
        root.addView(code, match());
        final String[] createdPairingCode = {""};
        createPairing.setOnClickListener(v -> {
            createPairing.setEnabled(false);
            createPairing.setText("بيتعمل الرمز…");
            new Thread(() -> {
                try {
                    JSONObject reply = Api.post(SERVER, "/api/phone/pairing",
                            new JSONObject(), "Bearer " + Store.session(this));
                    String created = reply.getString("code");
                    int expires = reply.optInt("expires_in_seconds", 600);
                    runOnUiThread(() -> {
                        createdPairingCode[0] = created;
                        pairingCode.setText(created);
                        pairingCode.setVisibility(View.VISIBLE);
                        pairingExpiry.setText("الرمز صالح لمدة "
                                + Math.max(1, expires / 60) + " دقايق");
                        pairingExpiry.setVisibility(View.VISIBLE);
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
            }).start();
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
        TextView status = text("", 15, MUTED, false);

        Button pair = primaryButton("اقرن التليفون");
        pair.setOnClickListener(v -> {
            String c = code.getText().toString().trim();
            if (c.length() != 6) { toast("اكتب رمز الإقران 6 أرقام"); return; }
            new Thread(() -> {
                try {
                    JSONObject body = new JSONObject().put("code", c)
                            .put("name", android.os.Build.MODEL);
                    JSONObject reply = Api.post(SERVER, "/api/phone/pair", body, "");
                    Store.saveToken(this, reply.getString("device_token"));
                    Store.setServer(this, SERVER);
                    Store.setStopped(this, false);
                    Store.log(this, "التليفون اتقرن بنجاح");
                    runOnUiThread(() -> { toast("اتقرن. فعّل إذن التحكم من الإعدادات."); refreshSettings(status); });
                } catch (Exception e) {
                    runOnUiThread(() -> toast("الإقران فشل: " + e.getMessage()));
                }
            }).start();
        });
        root.addView(pair, match());

        Button permission = secondaryButton("فعّل إذن التحكم من إعدادات أندرويد");
        permission.setOnClickListener(v ->
                startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)));
        root.addView(permission, match());

        Button stop = secondaryButton("");
        stop.setOnClickListener(v -> {
            boolean next = !Store.stopped(this);
            Store.setStopped(this, next);
            Store.log(this, next ? "إيقاف فوري من التليفون" : "تشغيل التحكم من التليفون");
            refreshSettings(status);
            stop.setText(Store.stopped(this) ? "شغّل التحكم" : "إيقاف فوري");
        });
        stop.setText(Store.stopped(this) ? "شغّل التحكم" : "إيقاف فوري");
        root.addView(stop, match());

        Button unpair = secondaryButton("إلغاء الإقران");
        unpair.setOnClickListener(v -> { Store.unpair(this); refreshSettings(status); });
        root.addView(unpair, match());

        root.addView(status);
        root.addView(text("سجل الإجراءات", 17, WHITE, true));
        root.addView(text(Store.logText(this), 13, MUTED, false));

        Button back = secondaryButton("ارجع للشات");
        back.setOnClickListener(v -> showChat());
        root.addView(back, match());

        Button logout = secondaryButton("تسجيل خروج");
        logout.setOnClickListener(v -> { Store.clearSession(this); showWelcome(); });
        root.addView(logout, match());
        TextView ownerFoot = text("X AI · YE", 12, MUTED, false);
        ownerFoot.setGravity(Gravity.CENTER);
        root.addView(ownerFoot, match());

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
        refreshSettings(status);
    }

    /** Owner panel: all users -> their conversations -> messages.
     *  The server enforces owner-only (403 for everyone else). */
    private void showOwnerPanel() {
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setPadding(dp(20), dp(20), dp(20), dp(20));
        root.addView(text("👑 لوحة المالك", 24, WHITE, true));
        root.addView(text("كل المستخدمين ومحادثاتهم. كل دخول وعرض "
                + "محادثة بيتسجل في سجل الإدارة.", 14, MUTED, false));
        LinearLayout list = column();
        root.addView(list);
        Button back = secondaryButton("ارجع للإعدادات");
        back.setOnClickListener(v -> showSettings());
        root.addView(back, match());
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
        list.addView(text("بيتحمل المستخدمين…", 15, MUTED, false));
        new Thread(() -> {
            try {
                JSONObject reply = Api.get(SERVER, "/api/admin/users?per_page=100",
                        "Bearer " + Store.session(this));
                JSONArray users = reply.optJSONArray("users");
                runOnUiThread(() -> {
                    list.removeAllViews();
                    if (users == null || users.length() == 0) {
                        list.addView(text("لا يوجد مستخدمون", 15, MUTED, false));
                        return;
                    }
                    for (int i = 0; i < users.length(); i++) {
                        JSONObject u = users.optJSONObject(i);
                        if (u == null) continue;
                        String label = u.optString("username")
                                + "  •  " + u.optInt("conversations") + " محادثة"
                                + "  •  " + u.optInt("messages") + " رسالة";
                        Button b = secondaryButton(label);
                        String uid = u.optString("id");
                        b.setOnClickListener(v ->
                                showOwnerConversations(uid, u.optString("username")));
                        list.addView(b, match());
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    list.removeAllViews();
                    list.addView(text("ما اتفتحتش اللوحة: " + e.getMessage()
                            + "\nاتأكد إنك مسجل بإيميل المالك.",
                            15, Color.rgb(248, 113, 113), false));
                });
            }
        }).start();
    }

    private void showOwnerConversations(String userId, String username) {
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setPadding(dp(20), dp(20), dp(20), dp(20));
        root.addView(text("محادثات " + username, 22, WHITE, true));
        LinearLayout list = column();
        root.addView(list);
        Button back = secondaryButton("ارجع للمستخدمين");
        back.setOnClickListener(v -> showOwnerPanel());
        root.addView(back, match());
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
        list.addView(text("بيتحمل…", 15, MUTED, false));
        new Thread(() -> {
            try {
                JSONObject reply = Api.get(SERVER,
                        "/api/admin/users/" + userId + "/conversations?per_page=100",
                        "Bearer " + Store.session(this));
                JSONArray convs = reply.optJSONArray("conversations");
                runOnUiThread(() -> {
                    list.removeAllViews();
                    if (convs == null || convs.length() == 0) {
                        list.addView(text("مفيش محادثات", 15, MUTED, false));
                        return;
                    }
                    for (int i = 0; i < convs.length(); i++) {
                        JSONObject cv = convs.optJSONObject(i);
                        if (cv == null) continue;
                        Button b = secondaryButton(cv.optString("title", "محادثة")
                                + "  •  " + cv.optInt("messages") + " رسالة");
                        String cid = cv.optString("id");
                        b.setOnClickListener(v -> showOwnerMessages(
                                cid, cv.optString("title", "محادثة")));
                        list.addView(b, match());
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> toast("فشل: " + e.getMessage()));
            }
        }).start();
    }

    private void showOwnerMessages(String conversationId, String title) {
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setPadding(dp(20), dp(20), dp(20), dp(20));
        root.addView(text(title, 22, WHITE, true));
        LinearLayout list = column();
        root.addView(list);
        Button back = secondaryButton("ارجع");
        back.setOnClickListener(v -> showOwnerPanel());
        root.addView(back, match());
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
        list.addView(text("بيتحمل…", 15, MUTED, false));
        new Thread(() -> {
            try {
                JSONObject reply = Api.get(SERVER,
                        "/api/admin/conversations/" + conversationId
                                + "/messages?per_page=100",
                        "Bearer " + Store.session(this));
                JSONArray msgs = reply.optJSONArray("messages");
                runOnUiThread(() -> {
                    list.removeAllViews();
                    if (msgs == null || msgs.length() == 0) {
                        list.addView(text("مفيش رسائل", 15, MUTED, false));
                        return;
                    }
                    for (int i = 0; i < msgs.length(); i++) {
                        JSONObject m = msgs.optJSONObject(i);
                        if (m == null) continue;
                        list.addView(text(m.optString("role") + ": "
                                + m.optString("content"), 15, WHITE, false));
                    }
                });
            } catch (Exception e) {
                runOnUiThread(() -> toast("فشل: " + e.getMessage()));
            }
        }).start();
    }

    private void animateScreen(View root) {
        AnimationSet enter = new AnimationSet(true);
        enter.addAnimation(new AlphaAnimation(0f, 1f));
        enter.addAnimation(new TranslateAnimation(0, 0, dp(18), 0));
        enter.setDuration(300);
        root.startAnimation(enter);
    }

    private void refreshSettings(TextView status) {
        status.setText("الحالة: " + (Store.paired(this) ? "مقترن" : "مش مقترن")
                + (Store.stopped(this) ? " — التحكم موقوف"
                        : " — التحكم شغال لو الإذن مفعّل"));
    }

    // -------------------------------------------------------------- helpers
    private LinearLayout column() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        return layout;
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
        view.setLineSpacing(dp(2), 1.1f);
        view.setPadding(0, dp(6), 0, dp(6));
        return view;
    }

    private EditText input(String hint, int type) {
        EditText view = new EditText(this);
        view.setHint(hint);
        view.setHintTextColor(MUTED);
        view.setTextColor(WHITE);
        view.setInputType(type);
        view.setSingleLine(true);
        view.setPadding(dp(16), dp(14), dp(16), dp(14));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(SURFACE);
        bg.setCornerRadius(dp(16));
        bg.setStroke(dp(1), BORDER);
        view.setBackground(bg);
        return view;
    }

    /** Quiet round icon button for the header (not a big green slab). */
    private Button iconButton(String glyph, String description) {
        Button view = new Button(this);
        view.setText(glyph);
        view.setTextColor(WHITE);
        view.setTextSize(19);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setContentDescription(description);
        view.setPadding(0, 0, 0, 0);
        GradientDrawable bg = new GradientDrawable();
        bg.setShape(GradientDrawable.OVAL);
        bg.setColor(SURFACE);
        bg.setStroke(dp(1), BORDER);
        view.setBackground(bg);
        return view;
    }

    /** Main action: white pill, black text — one per screen where possible. */
    private Button primaryButton(String label) {
        Button view = new Button(this);
        view.setText(label);
        view.setTextColor(BG);
        view.setTextSize(16);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setPadding(dp(18), dp(13), dp(18), dp(13));
        view.setAllCaps(false);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(WHITE);
        bg.setCornerRadius(dp(999));
        view.setBackground(bg);
        return view;
    }

    /** Quiet action: neutral surface, thin border, white text. */
    private Button secondaryButton(String label) {
        Button view = new Button(this);
        view.setText(label);
        view.setTextColor(WHITE);
        view.setTextSize(15);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        view.setPadding(dp(18), dp(12), dp(18), dp(12));
        view.setAllCaps(false);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(SURFACE);
        bg.setCornerRadius(dp(999));
        bg.setStroke(dp(1), BORDER);
        view.setBackground(bg);
        return view;
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density);
    }

    private void toast(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }
}
