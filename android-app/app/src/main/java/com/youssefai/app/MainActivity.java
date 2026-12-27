package com.youssefai.app;

import android.Manifest;
import android.app.Activity;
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
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.Locale;

/**
 * YOUSSEF AI native Android app (no WebView, no external libraries).
 * First launch: name + age -> guest account -> straight into chat.
 * Phone control / pairing lives in Settings, never the first screen.
 */
public class MainActivity extends Activity {
    static final String SERVER = "https://youssef-ai-production.up.railway.app";
    private static final int BG = Color.rgb(10, 10, 12);
    private static final int CARD = Color.rgb(28, 28, 34);
    private static final int GREEN = Color.rgb(163, 230, 53);
    private static final int WHITE = Color.WHITE;
    private static final int MUTED = Color.rgb(170, 170, 180);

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
    private TextView voiceTranscript;
    private Button voiceTalkButton;
    private Button voiceRecordButton;
    private Button voiceMuteButton;
    private String pendingVoiceAction = "";

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        if (Store.session(this).isEmpty() || Store.name(this).isEmpty()) {
            showWelcome();
        } else {
            showChat();
        }
    }

    // ------------------------------------------------------------- welcome
    private void showWelcome() {
        LinearLayout root = column();
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(28), dp(48), dp(28), dp(28));

        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        root.addView(icon, new LinearLayout.LayoutParams(dp(110), dp(110)));
        root.addView(text("YOUSSEF AI", 30, WHITE, true));
        root.addView(text("أهلًا بيك! قولي اسمك وسنك وندخل على الشات على طول.", 16, MUTED, false));

        EditText name = input("اسمك إيه؟", InputType.TYPE_CLASS_TEXT);
        EditText age = input("سنك كام؟", InputType.TYPE_CLASS_NUMBER);
        root.addView(name, match());
        root.addView(age, match());

        Button start = greenButton("ابدأ");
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

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
    }

    // ---------------------------------------------------------------- chat
    private void showChat() {
        LinearLayout root = column();
        root.setBackgroundColor(BG);

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(dp(16), dp(12), dp(16), dp(12));
        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        header.addView(icon, new LinearLayout.LayoutParams(dp(40), dp(40)));
        TextView title = text("  YOUSSEF AI", 20, WHITE, true);
        header.addView(title, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button settings = greenButton("الإعدادات");
        settings.setOnClickListener(v -> showSettings());
        header.addView(settings);
        root.addView(header);

        chatScroll = new ScrollView(this);
        messages = column();
        messages.setPadding(dp(14), dp(8), dp(14), dp(8));
        chatScroll.addView(messages);
        root.addView(chatScroll, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1));

        typing = text("", 14, MUTED, false);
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
        bar.setPadding(dp(10), dp(8), dp(10), dp(12));
        Button attach = new Button(this);
        attach.setText("⋮");
        attach.setTextColor(WHITE);
        attach.setTextSize(30);
        attach.setTypeface(Typeface.DEFAULT_BOLD);
        attach.setBackgroundColor(Color.TRANSPARENT);
        attach.setContentDescription("ارفع صورة أو ملف أو فيديو");
        attach.setOnClickListener(v -> pickAttachment());
        bar.addView(attach, new LinearLayout.LayoutParams(dp(52), dp(52)));
        Button mic = greenButton("🎙");
        mic.setContentDescription("محادثة صوتية وتسجيل ريكورد");
        mic.setTextSize(20);
        mic.setOnClickListener(v -> showVoice());
        bar.addView(mic, new LinearLayout.LayoutParams(dp(52), dp(52)));
        chatInput = input("اكتب رسالتك…", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        chatInput.setSingleLine(false);
        chatInput.setMaxLines(4);
        LinearLayout.LayoutParams inputParams = new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1);
        inputParams.setMargins(dp(6), 0, dp(6), 0);
        bar.addView(chatInput, inputParams);
        Button send = new Button(this);
        send.setText("↑");
        send.setTextColor(Color.BLACK);
        send.setTextSize(28);
        send.setTypeface(Typeface.DEFAULT_BOLD);
        send.setContentDescription("ابعت");
        GradientDrawable circle = new GradientDrawable();
        circle.setShape(GradientDrawable.OVAL);
        circle.setColor(GREEN);
        send.setBackground(circle);
        send.setOnClickListener(v -> sendMessage());
        bar.addView(send, new LinearLayout.LayoutParams(dp(54), dp(54)));
        root.addView(bar);

        setContentView(root);
        addBubble("أهلًا " + Store.name(this) + "! أنا YOUSSEF AI. "
                + "اسألني أي حاجة، أو قولي أعملك لعبة أو فيديو أو تطبيق.", false);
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
        Button remove = greenButton("✕");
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
                Button open = greenButton("افتح الإعدادات");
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
        if (voiceMode) setVoiceStatus("YOUSSEF AI بيفكر…");
        else typing.setText("YOUSSEF AI بيكتب…");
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
        TextView bubble = text(value, 16, mine ? Color.BLACK : WHITE, false);
        bubble.setPadding(dp(14), dp(10), dp(14), dp(10));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(mine ? GREEN : CARD);
        bg.setCornerRadius(dp(16));
        bubble.setBackground(bg);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        params.gravity = mine ? Gravity.START : Gravity.END;
        params.setMargins(dp(4), dp(5), dp(4), dp(5));
        messages.addView(bubble, params);
        chatScroll.post(() -> chatScroll.fullScroll(View.FOCUS_DOWN));
    }

    // --------------------------------------------------------------- voice
    private void showVoice() {
        voiceMode = true;
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(24), dp(36), dp(24), dp(24));

        ImageView icon = new ImageView(this);
        icon.setImageResource(R.mipmap.ic_launcher);
        root.addView(icon, new LinearLayout.LayoutParams(dp(96), dp(96)));
        root.addView(text("محادثة صوتية", 26, WHITE, true));
        voiceStatus = text("دوس «اتكلم» وقول اللي عايزه، أو سجل ريكورد وابعه.",
                17, MUTED, false);
        voiceStatus.setGravity(Gravity.CENTER);
        root.addView(voiceStatus, match());
        voiceTranscript = text("", 18, WHITE, false);
        voiceTranscript.setGravity(Gravity.CENTER);
        root.addView(voiceTranscript, match());

        voiceTalkButton = greenButton("🎙 اتكلم لايف");
        voiceTalkButton.setOnClickListener(v -> {
            if (listening) stopListening();
            else {
                liveConversation = true;
                ensureMicPermission("live");
            }
        });
        root.addView(voiceTalkButton, match());

        voiceRecordButton = greenButton("⏺ سجل ريكورد");
        voiceRecordButton.setOnClickListener(v -> {
            if (recording) stopRecordingAndSend();
            else ensureMicPermission("record");
        });
        root.addView(voiceRecordButton, match());

        voiceMuteButton = greenButton(muted ? "🔊 شغل صوت الرد" : "🔇 اكتم صوت الرد");
        voiceMuteButton.setOnClickListener(v -> {
            muted = !muted;
            if (muted && tts != null) tts.stop();
            voiceMuteButton.setText(muted ? "🔊 شغل صوت الرد" : "🔇 اكتم صوت الرد");
            setVoiceStatus(muted ? "صوت الرد مكتوم، الرد هيظهر مكتوب."
                    : "صوت الرد شغال.");
        });
        root.addView(voiceMuteButton, match());

        Button stop = greenButton("⏹ وقف");
        stop.setOnClickListener(v -> stopVoice());
        root.addView(stop, match());

        Button back = greenButton("ارجع للشات");
        back.setOnClickListener(v -> {
            stopVoice();
            voiceMode = false;
            showChat();
        });
        root.addView(back, match());

        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            setVoiceStatus("التعرف على الصوت مش متاح على الجهاز ده. "
                    + "تقدر تسجل ريكورد وتبعته، وهنحاول نفرغه على السيرفر.");
            voiceTalkButton.setEnabled(false);
        }
        setContentView(root);
    }

    private void ensureMicPermission(String action) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED) {
            if ("record".equals(action)) startRecording();
            else startListening();
            return;
        }
        pendingVoiceAction = action;
        requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, MIC_PERMISSION);
    }

    @Override public void onRequestPermissionsResult(int requestCode,
            String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != MIC_PERMISSION) return;
        boolean granted = grantResults.length > 0
                && grantResults[0] == PackageManager.PERMISSION_GRANTED;
        if (!granted) {
            setVoiceStatus("من غير إذن المايك مش هقدر أسمعك أو أسجل. "
                    + "دوس الزر تاني ووافق لما أندرويد يسألك.");
            liveConversation = false;
            return;
        }
        if ("record".equals(pendingVoiceAction)) startRecording();
        else if ("live".equals(pendingVoiceAction)) startListening();
        pendingVoiceAction = "";
    }

    private void startListening() {
        if (!voiceMode || listening || sending || recording) return;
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
                    runOnUiThread(() -> setVoiceStatus("YOUSSEF AI بيرد…"));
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
            tts.speak(value, TextToSpeech.QUEUE_FLUSH, params, "youssef-reply");
        });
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
                tts.setSpeechRate(1.0f);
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
    }

    @Override protected void onPause() {
        super.onPause();
        if (voiceMode) stopVoice();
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
            Button save = greenButton("حفظ " + field[1]);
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

        root.addView(text("التحكم في التليفون", 19, WHITE, true));
        root.addView(text("اختياري: اقرن تليفونك عشان YOUSSEF AI يفتح تطبيقات "
                + "ويكتب بإذنك. تقدر توقفه أو تلغي الإقران في أي وقت، "
                + "وإرسال أي رسالة محتاج تأكيدك الأول.", 15, MUTED, false));
        EditText code = input("رمز الإقران (6 أرقام من موقع YOUSSEF AI)",
                InputType.TYPE_CLASS_NUMBER);
        root.addView(code, match());
        TextView status = text("", 15, MUTED, false);

        Button pair = greenButton("اقرن التليفون");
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

        Button permission = greenButton("فعّل إذن التحكم من إعدادات أندرويد");
        permission.setOnClickListener(v ->
                startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)));
        root.addView(permission, match());

        Button stop = greenButton("");
        stop.setOnClickListener(v -> {
            boolean next = !Store.stopped(this);
            Store.setStopped(this, next);
            Store.log(this, next ? "إيقاف فوري من التليفون" : "تشغيل التحكم من التليفون");
            refreshSettings(status);
            stop.setText(Store.stopped(this) ? "شغّل التحكم" : "إيقاف فوري");
        });
        stop.setText(Store.stopped(this) ? "شغّل التحكم" : "إيقاف فوري");
        root.addView(stop, match());

        Button unpair = greenButton("إلغاء الإقران");
        unpair.setOnClickListener(v -> { Store.unpair(this); refreshSettings(status); });
        root.addView(unpair, match());

        root.addView(status);
        root.addView(text("سجل الإجراءات", 17, WHITE, true));
        root.addView(text(Store.logText(this), 13, MUTED, false));

        Button back = greenButton("ارجع للشات");
        back.setOnClickListener(v -> showChat());
        root.addView(back, match());

        Button logout = greenButton("تسجيل خروج");
        logout.setOnClickListener(v -> { Store.clearSession(this); showWelcome(); });
        root.addView(logout, match());

        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(BG);
        scroll.addView(root);
        setContentView(scroll);
        refreshSettings(status);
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
        view.setPadding(dp(14), dp(12), dp(14), dp(12));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(CARD);
        bg.setCornerRadius(dp(12));
        view.setBackground(bg);
        return view;
    }

    private Button greenButton(String label) {
        Button view = new Button(this);
        view.setText(label);
        view.setTextColor(Color.BLACK);
        view.setTypeface(Typeface.DEFAULT_BOLD);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(GREEN);
        bg.setCornerRadius(dp(12));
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
