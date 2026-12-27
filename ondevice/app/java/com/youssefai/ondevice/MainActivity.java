package com.youssefai.ondevice;

import android.app.Activity;
import android.content.Intent;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Locale;

/**
 * One screen, fully offline chat with a small GGUF model running through
 * llama.cpp on the phone's own CPU.
 *
 * Nothing leaves the device: the only network call in this class is the
 * optional one-time model download.
 */
public class MainActivity extends Activity {

    /**
     * The models this app can fetch. Order matters: index 0 is the default.
     * The labels are the honest trade-off measured on a 1 vCPU machine, not a
     * marketing claim: see ondevice/MODELS.md for the actual test output.
     */
    private static final String[][] CATALOG = {
            {"qwen2.5-3b-instruct-q4_k_m.gguf", "2.0 GB",
             "Qwen2.5 3B — بيتكلم مصري فعلاً · أبطأ حاجة",
             "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf"},
            {"google_gemma-3-1b-it-Q4_K_M.gguf", "0.8 GB",
             "Gemma 3 1B — أسرع ٩ مرات وبتحل الحساب · بترغي أحياناً",
             "https://huggingface.co/bartowski/google_gemma-3-1b-it-GGUF/resolve/main/google_gemma-3-1b-it-Q4_K_M.gguf"},
            {"qwen2.5-1.5b-instruct-q4_k_m.gguf", "1.1 GB",
             "Qwen2.5 1.5B — أسرع · عربي أضعف",
             "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf"},
            {"qwen2.5-0.5b-instruct-q4_k_m.gguf", "0.5 GB",
             "Qwen2.5 0.5B — أصغر حاجة · عربي ضعيف",
             "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf"},
    };
    private static final String SYSTEM_PROMPT =
            "أنت يوسف AI، مساعد ذكي شغال جوه تليفون المستخدم من غير إنترنت. "
            + "اتكلم بالعربي المصري البسيط، وردودك تكون قصيرة ومفيدة.";
    private static final int N_CTX = 1024;
    private static final int MAX_TOKENS = 192;
    private static final int REQ_IMPORT = 42;

    private static final int BG = 0xFF0E1116;
    private static final int FG = 0xFFE8EAED;
    private static final int DIM = 0xFF9AA0A6;
    private static final int ACCENT = 0xFF7C4DFF;
    private static final int USER_BUBBLE = 0xFF2A2F3A;
    private static final int BOT_BUBBLE = 0xFF17202B;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private final ArrayList<String[]> history = new ArrayList<>(); // {role, text}
    private final ArrayList<File> modelFiles = new ArrayList<>();

    private LinearLayout messageList;
    private ScrollView scroller;
    private EditText input;
    private Button sendBtn, stopBtn, downloadBtn, importBtn;
    private TextView statusView, speedView;
    private Spinner modelSpinner;
    private ArrayAdapter<String> spinnerAdapter;

    private File modelsDir;
    private long session = 0L;
    private volatile boolean generating = false;
    private volatile boolean busyLoading = false;
    private int threads = 4;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        int cores = Runtime.getRuntime().availableProcessors();
        threads = Math.max(1, Math.min(4, cores));

        modelsDir = new File(getFilesDir(), "models");
        if (!modelsDir.exists() && !modelsDir.mkdirs()) {
            Toast.makeText(this, "مش قادر أعمل فولدر الموديلات", Toast.LENGTH_LONG).show();
        }

        setContentView(buildUi());
        refreshModels();
    }

    // ---------------------------------------------------------------- UI

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private View buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(BG);
        root.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        root.setPadding(dp(12), dp(12), dp(12), dp(8));

        TextView title = new TextView(this);
        title.setText("يوسف AI — على الجهاز");
        title.setTextColor(FG);
        title.setTextSize(20);
        title.setGravity(Gravity.CENTER);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("موديل حقيقي شغال جوه التليفون، من غير إنترنت ومن غير حساب");
        sub.setTextColor(DIM);
        sub.setTextSize(12);
        sub.setGravity(Gravity.CENTER);
        sub.setPadding(0, dp(2), 0, dp(8));
        root.addView(sub);

        statusView = new TextView(this);
        statusView.setTextColor(DIM);
        statusView.setTextSize(12);
        statusView.setGravity(Gravity.CENTER);
        statusView.setPadding(0, 0, 0, dp(6));
        root.addView(statusView);

        speedView = new TextView(this);
        speedView.setTextColor(ACCENT);
        speedView.setTextSize(12);
        speedView.setGravity(Gravity.CENTER);
        speedView.setPadding(0, 0, 0, dp(6));
        root.addView(speedView);

        LinearLayout modelRow = new LinearLayout(this);
        modelRow.setOrientation(LinearLayout.HORIZONTAL);
        modelRow.setGravity(Gravity.CENTER_VERTICAL);

        modelSpinner = new Spinner(this);
        spinnerAdapter = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, new ArrayList<String>());
        spinnerAdapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        modelSpinner.setAdapter(spinnerAdapter);
        modelSpinner.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                if (position >= 0 && position < modelFiles.size()) {
                    File f = modelFiles.get(position);
                    if (!isLoaded(f)) {
                        loadModel(f);
                    }
                }
            }

            @Override
            public void onNothingSelected(AdapterView<?> parent) { }
        });
        LinearLayout.LayoutParams spinLp = new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        modelRow.addView(modelSpinner, spinLp);

        downloadBtn = smallButton("نزّل الموديل");
        downloadBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { chooseModelToDownload(); }
        });
        modelRow.addView(downloadBtn);

        importBtn = smallButton("استورد ملف");
        importBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { pickModelFile(); }
        });
        modelRow.addView(importBtn);
        root.addView(modelRow);

        scroller = new ScrollView(this);
        LinearLayout.LayoutParams scrollLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f);
        scrollLp.topMargin = dp(8);
        messageList = new LinearLayout(this);
        messageList.setOrientation(LinearLayout.VERTICAL);
        scroller.addView(messageList, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        root.addView(scroller, scrollLp);

        LinearLayout inputRow = new LinearLayout(this);
        inputRow.setOrientation(LinearLayout.HORIZONTAL);
        inputRow.setGravity(Gravity.CENTER_VERTICAL);

        input = new EditText(this);
        input.setHint("اكتب سؤالك…");
        input.setTextColor(FG);
        input.setHintTextColor(DIM);
        input.setTextSize(15);
        input.setGravity(Gravity.RIGHT | Gravity.CENTER_VERTICAL);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        input.setMaxLines(4);
        input.setBackgroundColor(USER_BUBBLE);
        input.setPadding(dp(10), dp(8), dp(10), dp(8));
        LinearLayout.LayoutParams inLp = new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        inputRow.addView(input, inLp);

        sendBtn = smallButton("ابعت");
        sendBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) { send(); }
        });
        inputRow.addView(sendBtn);

        stopBtn = smallButton("وقف");
        stopBtn.setEnabled(false);
        stopBtn.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                if (session != 0L) {
                    LlamaBridge.nativeCancel(session);
                    statusView.setText("بوقف…");
                }
            }
        });
        inputRow.addView(stopBtn);

        LinearLayout.LayoutParams rowLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rowLp.topMargin = dp(6);
        root.addView(inputRow, rowLp);

        return root;
    }

    private Button smallButton(String label) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextSize(13);
        b.setTextColor(Color.WHITE);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(ACCENT);
        bg.setCornerRadius(dp(10));
        b.setBackground(bg);
        b.setPadding(dp(10), dp(4), dp(10), dp(4));
        return b;
    }

    private TextView addBubble(String text, boolean mine) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextColor(FG);
        tv.setTextSize(15);
        tv.setLineSpacing(dp(3), 1f);
        tv.setPadding(dp(12), dp(9), dp(12), dp(9));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(mine ? USER_BUBBLE : BOT_BUBBLE);
        bg.setCornerRadius(dp(12));
        tv.setBackground(bg);

        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(6);
        lp.gravity = mine ? Gravity.START : Gravity.END;
        messageList.addView(tv, lp);
        scrollDown();
        return tv;
    }

    private void scrollDown() {
        scroller.post(new Runnable() {
            @Override
            public void run() { scroller.fullScroll(View.FOCUS_DOWN); }
        });
    }

    // ------------------------------------------------------------ models

    private File loadedFile = null;

    private boolean isLoaded(File f) {
        return session != 0L && loadedFile != null && loadedFile.getAbsolutePath().equals(f.getAbsolutePath());
    }

    private void refreshModels() {
        modelFiles.clear();
        File[] found = modelsDir.listFiles();
        if (found != null) {
            Arrays.sort(found);
            for (File f : found) {
                if (f.isFile() && f.getName().toLowerCase(Locale.US).endsWith(".gguf")) {
                    modelFiles.add(f);
                }
            }
        }
        spinnerAdapter.clear();
        for (File f : modelFiles) {
            spinnerAdapter.add(f.getName() + "  (" + (f.length() / (1024 * 1024)) + " MB)");
        }
        spinnerAdapter.notifyDataSetChanged();

        if (modelFiles.isEmpty()) {
            statusView.setText("مفيش موديل على الجهاز. دوس «نزّل الموديل» (مرة واحدة، حوالي ٤٧٠ ميجا) أو «استورد ملف».");
        } else if (session == 0L) {
            loadModel(modelFiles.get(0));
        }
    }

    private void loadModel(final File f) {
        if (busyLoading || generating) {
            return;
        }
        if (session != 0L) {
            final long old = session;
            session = 0L;
            loadedFile = null;
            new Thread(new Runnable() {
                @Override
                public void run() { LlamaBridge.nativeFree(old); }
            }).start();
        }
        busyLoading = true;
        statusView.setText("بحمّل الموديل… (ممكن ياخد ١٠–٣٠ ثانية)");
        speedView.setText("");
        sendBtn.setEnabled(false);

        new Thread(new Runnable() {
            @Override
            public void run() {
                final String[] err = new String[1];
                final long h = LlamaBridge.nativeLoad(f.getAbsolutePath(), N_CTX, threads, err);
                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        busyLoading = false;
                        sendBtn.setEnabled(true);
                        if (h == 0L) {
                            statusView.setText("فشل تحميل الموديل: " + (err[0] == null ? "سبب غير معروف" : err[0]));
                            return;
                        }
                        session = h;
                        loadedFile = f;
                        String desc = LlamaBridge.nativeDescribe(h);
                        statusView.setText("الموديل جاهز · " + desc);
                        if (history.isEmpty()) {
                            addBubble("أهلاً يوسف 👋 أنا شغال جوه تليفونك من غير إنترنت. اسألني أي حاجة.", false);
                        }
                    }
                });
            }
        }).start();
    }

    private void chooseModelToDownload() {
        if (busyLoading || generating) {
            return;
        }
        final String[] labels = new String[CATALOG.length];
        for (int i = 0; i < CATALOG.length; i++) {
            labels[i] = CATALOG[i][1] + "  ·  " + CATALOG[i][2];
        }
        new android.app.AlertDialog.Builder(this)
                .setTitle("اختار الموديل اللي عايز تنزّله")
                .setItems(labels, new android.content.DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(android.content.DialogInterface dialog, int which) {
                        downloadModel(which);
                    }
                })
                .setNegativeButton("إلغاء", null)
                .show();
    }

    private void downloadModel(int which) {
        final String modelName = CATALOG[which][0];
        final String modelUrl = CATALOG[which][3];
        if (busyLoading || generating) {
            return;
        }
        downloadBtn.setEnabled(false);
        statusView.setText("بنزّل الموديل… 0%");
        new Thread(new Runnable() {
            @Override
            public void run() {
                File target = new File(modelsDir, modelName);
                File part = new File(modelsDir, modelName + ".part");
                HttpURLConnection conn = null;
                try {
                    URL url = new URL(modelUrl);
                    conn = (HttpURLConnection) url.openConnection();
                    conn.setConnectTimeout(30000);
                    conn.setReadTimeout(60000);
                    conn.setRequestProperty("User-Agent", "youssef-ai-ondevice/1.0");
                    conn.connect();
                    final int code = conn.getResponseCode();
                    if (code / 100 != 2) {
                        throw new Exception("HTTP " + code);
                    }
                    final long total = conn.getContentLengthLong();
                    InputStream in = conn.getInputStream();
                    OutputStream out = new FileOutputStream(part);
                    byte[] buf = new byte[64 * 1024];
                    long done = 0L;
                    int lastPct = -1;
                    int r;
                    while ((r = in.read(buf)) > 0) {
                        out.write(buf, 0, r);
                        done += r;
                        if (total > 0) {
                            final int pct = (int) (done * 100 / total);
                            if (pct != lastPct && pct % 2 == 0) {
                                lastPct = pct;
                                final long doneMb = done / (1024 * 1024);
                                final long totalMb = total / (1024 * 1024);
                                ui.post(new Runnable() {
                                    @Override
                                    public void run() {
                                        statusView.setText("بنزّل الموديل… " + pct + "%  (" + doneMb + "/" + totalMb + " ميجا)");
                                    }
                                });
                            }
                        }
                    }
                    out.close();
                    in.close();
                    if (!part.renameTo(target)) {
                        throw new Exception("مش قادر أحفظ الملف");
                    }
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            downloadBtn.setEnabled(true);
                            statusView.setText("الموديل اتنزّل. بحمّله في الرام…");
                            refreshModels();
                        }
                    });
                } catch (final Exception e) {
                    if (part.exists()) {
                        part.delete();
                    }
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            downloadBtn.setEnabled(true);
                            statusView.setText("فشل التنزيل: " + e.getMessage() + " — جرّب تاني أو استورد الملف.");
                        }
                    });
                } finally {
                    if (conn != null) {
                        conn.disconnect();
                    }
                }
            }
        }).start();
    }

    private void pickModelFile() {
        Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        i.addCategory(Intent.CATEGORY_OPENABLE);
        i.setType("*/*");
        startActivityForResult(i, REQ_IMPORT);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_IMPORT || resultCode != RESULT_OK || data == null || data.getData() == null) {
            return;
        }
        final Uri uri = data.getData();
        statusView.setText("بستورد الملف…");
        new Thread(new Runnable() {
            @Override
            public void run() {
                String name = "imported.gguf";
                Cursor c = getContentResolver().query(uri, null, null, null, null);
                if (c != null) {
                    int idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                    if (c.moveToFirst() && idx >= 0) {
                        String n = c.getString(idx);
                        if (n != null && n.length() > 0) {
                            name = n.replaceAll("[^A-Za-z0-9._-]", "_");
                        }
                    }
                    c.close();
                }
                if (!name.toLowerCase(Locale.US).endsWith(".gguf")) {
                    name = name + ".gguf";
                }
                try {
                    InputStream in = getContentResolver().openInputStream(uri);
                    File target = new File(modelsDir, name);
                    OutputStream out = new FileOutputStream(target);
                    byte[] buf = new byte[64 * 1024];
                    int r;
                    while ((r = in.read(buf)) > 0) {
                        out.write(buf, 0, r);
                    }
                    out.close();
                    in.close();
                    ui.post(new Runnable() {
                        @Override
                        public void run() { refreshModels(); }
                    });
                } catch (final Exception e) {
                    ui.post(new Runnable() {
                        @Override
                        public void run() {
                            statusView.setText("فشل الاستيراد: " + e.getMessage());
                        }
                    });
                }
            }
        }).start();
    }

    // -------------------------------------------------------- generation

    private String[] roles() {
        ArrayList<String> r = new ArrayList<>();
        r.add("system");
        for (String[] turn : history) {
            r.add(turn[0]);
        }
        return r.toArray(new String[0]);
    }

    private String[] contents() {
        ArrayList<String> c = new ArrayList<>();
        c.add(SYSTEM_PROMPT);
        for (String[] turn : history) {
            c.add(turn[1]);
        }
        return c.toArray(new String[0]);
    }

    /** Keep the tail of the conversation inside the context window. */
    private void trimHistory() {
        int chars = SYSTEM_PROMPT.length();
        int i = history.size() - 1;
        while (i >= 0 && chars + history.get(i)[1].length() < 3000) {
            chars += history.get(i)[1].length();
            i--;
        }
        // history[0..i] does not fit: drop it, keep the newest turns
        for (int k = 0; k <= i; k++) {
            history.remove(0);
        }
    }

    private void send() {
        if (generating || busyLoading) {
            return;
        }
        if (session == 0L) {
            Toast.makeText(this, "الموديل لسه مش محمّل", Toast.LENGTH_SHORT).show();
            return;
        }
        final String text = input.getText().toString().trim();
        if (text.length() == 0) {
            return;
        }
        input.setText("");
        addBubble(text, true);
        history.add(new String[]{"user", text});
        trimHistory();

        final TextView bubble = addBubble("…", false);
        generating = true;
        sendBtn.setEnabled(false);
        stopBtn.setEnabled(true);
        statusView.setText("بيفكر…");

        final long h = session;
        final String[] sendRoles = roles();
        final String[] sendContents = contents();
        final StringBuilder acc = new StringBuilder();
        final float[] stats = new float[7];
        final String[] err = new String[1];

        new Thread(new Runnable() {
            @Override
            public void run() {
                final String out = LlamaBridge.nativeGenerate(h, sendRoles, sendContents, MAX_TOKENS, 0.7f,
                        (int) (System.currentTimeMillis() & 0x7fffffff),
                        new LlamaBridge.TokenSink() {
                            @Override
                            public void onToken(final String piece) {
                                ui.post(new Runnable() {
                                    @Override
                                    public void run() {
                                        acc.append(piece);
                                        bubble.setText(acc.toString());
                                        scrollDown();
                                    }
                                });
                            }
                        }, stats, err);

                ui.post(new Runnable() {
                    @Override
                    public void run() {
                        generating = false;
                        sendBtn.setEnabled(true);
                        stopBtn.setEnabled(false);
                        if (out == null) {
                            statusView.setText("خطأ: " + (err[0] == null ? "مش معروف" : err[0]));
                            return;
                        }
                        String reply = acc.length() > 0 ? acc.toString() : out;
                        bubble.setText(reply.length() == 0 ? "(مفيش رد)" : reply);
                        history.add(new String[]{"assistant", reply});
                        statusView.setText(stats[5] > 0.5f ? "اتوقف" : "خلص");
                        speedView.setText(String.format(Locale.US,
                                "السرعة: %.1f توكن/ثانية  ·  %d توكن في %.1f ث  ·  prompt %d توكن في %.1f ث",
                                stats[4], (int) stats[3], stats[1] / 1000.0, (int) stats[2], stats[0] / 1000.0));
                        scrollDown();
                    }
                });
            }
        }).start();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        if (session != 0L) {
            LlamaBridge.nativeCancel(session);
        }
    }
}
