package com.youssefai.companion;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.provider.Settings;
import android.text.InputType;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

/** Pairing and control screen, in Egyptian Arabic, RTL. */
public class MainActivity extends Activity {
    private EditText serverInput;
    private EditText codeInput;
    private TextView status;
    private TextView logView;
    private Button stopButton;

    @Override protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().getDecorView().setLayoutDirection(View.LAYOUT_DIRECTION_RTL);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        root.setPadding(pad, pad, pad, pad);

        TextView title = text("YOUSSEF AI — التحكم في تليفونك بإذنك", 22);
        root.addView(title);
        root.addView(text("التطبيق ده بينفذ أوامر YOUSSEF AI على تليفونك انت بس، "
                + "بعد ما تقرنه وتفعّل إذن إمكانية الوصول بنفسك. تقدر توقفه أو تلغي "
                + "الإقران أو الإذن في أي وقت. إرسال أي رسالة محتاج تأكيدك على الشخص والنص الأول.", 15));

        serverInput = input("رابط السيرفر https://…", Store.server(this),
                InputType.TYPE_TEXT_VARIATION_URI);
        root.addView(serverInput);
        codeInput = input("رمز الإقران (6 أرقام من موقع YOUSSEF AI)", "",
                InputType.TYPE_CLASS_NUMBER);
        root.addView(codeInput);

        root.addView(button("اقرن التليفون", v -> pair()));
        root.addView(button("فعّل إذن التحكم من إعدادات أندرويد", v ->
                startActivity(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))));
        stopButton = button("", v -> toggleStop());
        root.addView(stopButton);
        root.addView(button("إلغاء الإقران", v -> {
            Store.unpair(this);
            refresh();
            toast("اتلغى الإقران. الغي الجهاز كمان من موقع YOUSSEF AI.");
        }));

        status = text("", 15);
        root.addView(status);
        root.addView(text("سجل الإجراءات", 18));
        logView = text("", 13);
        root.addView(logView);

        ScrollView scroll = new ScrollView(this);
        scroll.addView(root);
        setContentView(scroll);
        refresh();
    }

    @Override protected void onResume() {
        super.onResume();
        refresh();
    }

    private void pair() {
        String server = serverInput.getText().toString().trim();
        String code = codeInput.getText().toString().trim();
        if (!server.startsWith("https://") || code.length() != 6) {
            toast("اكتب رابط السيرفر https ورمز الإقران 6 أرقام");
            return;
        }
        Store.setServer(this, server);
        new Thread(() -> {
            try {
                JSONObject body = new JSONObject()
                        .put("code", code)
                        .put("name", android.os.Build.MODEL);
                JSONObject reply = Api.post(server, "/api/phone/pair", body, "");
                Store.saveToken(this, reply.getString("device_token"));
                Store.setStopped(this, false);
                Store.log(this, "التليفون اتقرن بنجاح");
                runOnUiThread(() -> { toast("اتقرن. فعّل إذن التحكم من الإعدادات."); refresh(); });
            } catch (Exception e) {
                runOnUiThread(() -> toast("الإقران فشل: " + e.getMessage()));
            }
        }).start();
    }

    private void toggleStop() {
        boolean next = !Store.stopped(this);
        Store.setStopped(this, next);
        Store.log(this, next ? "إيقاف فوري من التليفون" : "تشغيل التحكم من التليفون");
        refresh();
    }

    private void refresh() {
        if (status == null) return;
        status.setText("الحالة: " + (Store.paired(this) ? "مقترن" : "مش مقترن")
                + (Store.stopped(this) ? " — التحكم موقوف" : " — التحكم شغال لو الإذن مفعّل"));
        stopButton.setText(Store.stopped(this) ? "شغّل التحكم" : "إيقاف فوري");
        logView.setText(Store.logText(this));
    }

    private TextView text(String value, int size) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(size);
        view.setPadding(0, 12, 0, 12);
        return view;
    }

    private EditText input(String hint, String value, int type) {
        EditText view = new EditText(this);
        view.setHint(hint);
        view.setText(value);
        view.setInputType(type);
        view.setSingleLine(true);
        return view;
    }

    private Button button(String label, View.OnClickListener listener) {
        Button view = new Button(this);
        view.setText(label);
        view.setOnClickListener(listener);
        return view;
    }

    private void toast(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }
}
