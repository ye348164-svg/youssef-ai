package com.youssefai.app;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.provider.Settings;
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

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(12), dp(8), dp(12), dp(12));
        chatInput = input("اكتب رسالتك…", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        chatInput.setSingleLine(false);
        chatInput.setMaxLines(4);
        bar.addView(chatInput, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        Button send = greenButton("ابعت");
        send.setOnClickListener(v -> sendMessage());
        bar.addView(send);
        root.addView(bar);

        setContentView(root);
        addBubble("أهلًا " + Store.name(this) + "! أنا YOUSSEF AI. "
                + "اسألني أي حاجة، أو قولي أعملك لعبة أو فيديو أو تطبيق.", false);
    }

    private void sendMessage() {
        String message = chatInput.getText().toString().trim();
        if (message.isEmpty() || sending) return;
        sending = true;
        chatInput.setText("");
        addBubble(message, true);
        if (needsPhoneControl(message) && !Store.paired(this)) {
            // Permission is asked only when a request actually needs it.
            addBubble("عشان أنفذ ده على تليفونك محتاج إذن التحكم مرة واحدة. "
                    + "افتح الإعدادات واقرن التليفون وفعّل الإذن، وبعدها اطلب تاني.", false);
            Button open = greenButton("افتح الإعدادات");
            open.setOnClickListener(v -> showSettings());
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT);
            params.gravity = Gravity.END;
            params.setMargins(dp(4), dp(4), dp(4), dp(8));
            messages.addView(open, params);
            chatScroll.post(() -> chatScroll.fullScroll(View.FOCUS_DOWN));
            sending = false;
            return;
        }
        typing.setText("YOUSSEF AI بيكتب…");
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
                    typing.setText("");
                    addBubble(answer.isEmpty() ? "السيرفر ما ردش بنص." : answer, false);
                    if (!notice.isEmpty()) addBubble(notice, false);
                    sending = false;
                });
            } catch (Exception e) {
                // Honest server message (e.g. intelligence not enabled yet).
                runOnUiThread(() -> {
                    typing.setText("");
                    addBubble(e.getMessage(), false);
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

    // ------------------------------------------------------------ settings
    private void showSettings() {
        LinearLayout root = column();
        root.setBackgroundColor(BG);
        root.setPadding(dp(20), dp(20), dp(20), dp(20));
        root.addView(text("الإعدادات", 24, WHITE, true));
        root.addView(text("الاسم: " + Store.name(this) + "  •  السن: " + Store.age(this),
                16, MUTED, false));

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
