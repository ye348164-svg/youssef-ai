package com.youssefai.app;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;

import java.util.ArrayList;
import java.util.List;

/**
 * Optional wake-word listener: «إكس ايه آي» / "X AI". The old phrase
 * «يوسف ايه آي» still works so nobody has to relearn it after the rename.
 *
 * It runs only after the user turns it on in Settings and grants the
 * microphone permission. Android shows a persistent notification while it
 * listens. Speech recognition is provided by Android's speech service,
 * which may process audio according to that service's own privacy rules;
 * this app does not save the wake-word audio. The user can stop it from
 * Settings or from the notification at any moment. Android may still stop
 * the service to save battery or when another app needs the microphone.
 */
public class WakeWordService extends Service {
    static final String ACTION_START = "com.youssefai.app.WAKE_START";
    static final String ACTION_STOP = "com.youssefai.app.WAKE_STOP";
    static final String ACTION_PAUSE = "com.youssefai.app.WAKE_PAUSE";
    static final String ACTION_RESUME = "com.youssefai.app.WAKE_RESUME";
    static final String EXTRA_WAKE = "wake_word";
    static final String EXTRA_COMMAND = "wake_command";

    private static final String CHANNEL = "youssef-wake-word";
    private static final int NOTIFICATION_ID = 2201;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable restartListening = this::startListening;
    private SpeechRecognizer recognizer;
    private boolean listening;
    private boolean paused;
    private boolean destroyed;
    private int errorStreak;
    private String pendingCommand;
    private final Runnable pendingWake = () -> {
        String command = pendingCommand;
        pendingCommand = null;
        if (command != null && !paused && !destroyed) onWake(command);
    };

    static void start(Context context) {
        Intent intent = new Intent(context, WakeWordService.class)
                .setAction(ACTION_START);
        if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(intent);
        else context.startService(intent);
    }

    static void stop(Context context) {
        Intent intent = new Intent(context, WakeWordService.class)
                .setAction(ACTION_STOP);
        try { context.startService(intent); }
        catch (Exception ignored) { context.stopService(intent); }
    }

    static void pause(Context context) {
        if (!Store.wakeWordEnabled(context)) return;
        try {
            context.startService(new Intent(context, WakeWordService.class)
                    .setAction(ACTION_PAUSE));
        } catch (Exception ignored) {}
    }

    static void resume(Context context) {
        if (!Store.wakeWordEnabled(context)) return;
        try {
            Intent intent = new Intent(context, WakeWordService.class)
                    .setAction(ACTION_RESUME);
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(intent);
            else context.startService(intent);
        } catch (Exception ignored) {}
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? ACTION_START : intent.getAction();
        if (ACTION_STOP.equals(action)) {
            Store.setWakeWordEnabled(this, false);
            shutdown();
            return START_NOT_STICKY;
        }
        // Outside-app listening requires BOTH explicit permissions:
        // microphone, and (Android 13+) notifications, because the
        // persistent notification with its stop action is the
        // visible safeguard. If either is revoked, stop listening
        // instead of listening invisibly.
        if (!Store.wakeWordEnabled(this)
                || checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                        != PackageManager.PERMISSION_GRANTED
                || (Build.VERSION.SDK_INT >= 33
                        && checkSelfPermission(
                                Manifest.permission.POST_NOTIFICATIONS)
                                != PackageManager.PERMISSION_GRANTED)) {
            Store.log(this, "كلمة التنبيه وقفت: إذن المايك أو الإشعارات مش مفعّل");
            Store.setWakeWordEnabled(this, false);
            shutdown();
            return START_NOT_STICKY;
        }
        createChannel();
        boolean pausing = ACTION_PAUSE.equals(action);
        Notification notification = notification(pausing
                ? "كلمة التنبيه موقوفة مؤقتًا وانت جوه X AI. "
                        + "الإيقاف الكامل من زر «إيقاف كلمة التنبيه» تحت."
                : "المايك شغال عشان يسمع «إكس ايه آي» بس. "
                        + "دوس «إيقاف كلمة التنبيه» تحت عشان تقفله فورًا.",
                null);
        try {
            if (Build.VERSION.SDK_INT >= 30) {
                startForeground(NOTIFICATION_ID, notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
            } else {
                startForeground(NOTIFICATION_ID, notification);
            }
        } catch (Exception e) {
            // Android 12+/15 foreground-service start restrictions or
            // a just-revoked microphone permission: stop cleanly
            // instead of crashing the service (and the app process).
            Store.log(this, "كلمة التنبيه ما بدأتش: " + e.getMessage());
            Store.setWakeWordEnabled(this, false);
            shutdown();
            return START_NOT_STICKY;
        }
        if (pausing) {
            paused = true;
            cancelListening();
        } else {
            paused = false;
            scheduleListen(350);
        }
        return START_STICKY;
    }

    /** Android 15 foreground-service timeout callback (API 35; the
     *  microphone type has no timeout today, but if the platform
     *  ever imposes one we stop listening cleanly instead of being
     *  killed). No @Override so the file still compiles on SDK 34. */
    public void onTimeout(int startId, int fgsType) {
        Store.log(this, "كلمة التنبيه وقفت: مهلة خدمة المقدمة خلصت");
        Store.setWakeWordEnabled(this, false);
        shutdown();
    }

    @Override public void onDestroy() {
        destroyed = true;
        handler.removeCallbacksAndMessages(null);
        destroyRecognizer();
        super.onDestroy();
    }

    private void shutdown() {
        destroyed = true;
        handler.removeCallbacksAndMessages(null);
        destroyRecognizer();
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null || manager.getNotificationChannel(CHANNEL) != null) return;
        NotificationChannel channel = new NotificationChannel(
                CHANNEL, "كلمة تنبيه X AI",
                NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("إشعار ظاهر طول ما كلمة التنبيه شغالة");
        channel.setShowBadge(false);
        manager.createNotificationChannel(channel);
    }

    private Notification notification(String text, String wakeCommand) {
        Intent open = new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        if (wakeCommand != null) {
            // If Android blocks the background activity launch,
            // tapping this notification still opens live with the
            // exact command that was heard.
            open.putExtra(EXTRA_WAKE, true)
                    .putExtra(EXTRA_COMMAND, wakeCommand);
        }
        PendingIntent openPending = PendingIntent.getActivity(
                this, 1, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Intent stop = new Intent(this, WakeWordService.class)
                .setAction(ACTION_STOP);
        PendingIntent stopPending = PendingIntent.getService(
                this, 2, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder =
                new Notification.Builder(this, CHANNEL);
        return builder
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentTitle("X AI: المايك شغال لكلمة التنبيه")
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(openPending)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setCategory(Notification.CATEGORY_SERVICE)
                // Persistent in the shade, private on the lock screen.
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .addAction(new Notification.Action.Builder(
                        null, "إيقاف كلمة التنبيه", stopPending).build())
                .build();
    }

    private void updateNotification(String text) {
        updateNotification(text, null);
    }

    private void updateNotification(String text, String wakeCommand) {
        if (destroyed) return;
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager != null) {
            manager.notify(NOTIFICATION_ID,
                    notification(text, wakeCommand));
        }
    }

    /** Exactly one pending restart at a time (error storms on some
     *  OEM recognizers otherwise stack up duplicate sessions). */
    private void scheduleListen(long delayMs) {
        handler.removeCallbacks(restartListening);
        handler.postDelayed(restartListening, delayMs);
    }

    private void startListening() {
        if (destroyed || paused || listening
                || !Store.wakeWordEnabled(this)) return;
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            Store.log(this, "كلمة التنبيه وقفت: إذن المايك اتسحب");
            Store.setWakeWordEnabled(this, false);
            shutdown();
            return;
        }
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            Store.log(this, "كلمة التنبيه وقفت: التعرف على الصوت مش متاح");
            Store.setWakeWordEnabled(this, false);
            shutdown();
            return;
        }
        if (recognizer == null) {
            // Prefer the on-device recognizer (Android 13+) when the
            // device offers one: wake audio then stays on the phone
            // and listening survives weak/no network. Fall back to
            // the platform speech service, whose privacy rules the
            // settings screen already discloses.
            if (Build.VERSION.SDK_INT >= 33
                    && SpeechRecognizer.isOnDeviceRecognitionAvailable(this)) {
                recognizer = SpeechRecognizer
                        .createOnDeviceSpeechRecognizer(this);
            } else {
                recognizer = SpeechRecognizer.createSpeechRecognizer(this);
            }
            recognizer.setRecognitionListener(new RecognitionListener() {
                @Override public void onReadyForSpeech(Bundle params) {}
                @Override public void onBeginningOfSpeech() {}
                @Override public void onRmsChanged(float rmsdB) {}
                @Override public void onBufferReceived(byte[] buffer) {}
                @Override public void onEndOfSpeech() { listening = false; }
                @Override public void onError(int error) {
                    listening = false;
                    if (destroyed || paused) return;
                    if (error == SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS) {
                        Store.setWakeWordEnabled(WakeWordService.this, false);
                        shutdown();
                        return;
                    }
                    // Back off on repeated errors (busy mic, network)
                    // instead of hammering the recognizer; a clean
                    // no-match restarts almost immediately.
                    long delay;
                    if (error == SpeechRecognizer.ERROR_NO_MATCH
                            || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
                        errorStreak = 0;
                        delay = 300;
                    } else if (error == SpeechRecognizer.ERROR_RECOGNIZER_BUSY
                            || error == SpeechRecognizer.ERROR_CLIENT) {
                        // A wedged recognizer instance never recovers
                        // on some OEM builds; destroy it so the next
                        // restart builds a fresh one.
                        destroyRecognizer();
                        errorStreak++;
                        delay = Math.min(6000, 1200L * errorStreak);
                    } else {
                        errorStreak++;
                        delay = Math.min(8000, 750L * errorStreak);
                    }
                    scheduleListen(delay);
                }
                @Override public void onResults(Bundle results) {
                    listening = false;
                    errorStreak = 0;
                    handler.removeCallbacks(pendingWake);
                    pendingCommand = null;
                    if (checkResults(results)) return;
                    scheduleListen(350);
                }
                @Override public void onPartialResults(Bundle partialResults) {
                    // Do not fire on the first partial: the request
                    // after the wake phrase is usually still being
                    // spoken. Wait for a short stable pause, and keep
                    // the longest command heard so far.
                    String command = commandFrom(partialResults);
                    if (command == null) return;
                    if (pendingCommand == null
                            || command.length() >= pendingCommand.length()) {
                        pendingCommand = command;
                    }
                    handler.removeCallbacks(pendingWake);
                    handler.postDelayed(pendingWake,
                            command.isEmpty() ? 1400 : 900);
                }
                @Override public void onEvent(int eventType, Bundle params) {}
            });
        }
        Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ar-EG");
        intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "ar-EG");
        intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
        intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 5);
        intent.putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, getPackageName());
        intent.putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true);
        intent.putExtra(RecognizerIntent
                .EXTRA_SPEECH_INPUT_MINIMUM_LENGTH_MILLIS, 1200);
        intent.putExtra(RecognizerIntent
                .EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 900);
        intent.putExtra(RecognizerIntent
                .EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS,
                650);
        try {
            listening = true;
            recognizer.startListening(intent);
        } catch (Exception e) {
            listening = false;
            scheduleListen(1500);
        }
    }

    private String commandFrom(Bundle results) {
        if (results == null || paused || destroyed) return null;
        ArrayList<String> heard = results.getStringArrayList(
                SpeechRecognizer.RESULTS_RECOGNITION);
        if (heard == null) return null;
        for (String value : heard) {
            String command = commandAfterWakePhrase(value);
            if (command != null) return command;
        }
        return null;
    }

    private boolean checkResults(Bundle results) {
        String command = commandFrom(results);
        if (command == null) return false;
        onWake(command);
        return true;
    }

    private void onWake(String command) {
        paused = true;
        cancelListening();
        updateNotification("سمعتك — دوس هنا لو اللايف ما فتحش لوحده. "
                + "الإيقاف الكامل من زر «إيقاف كلمة التنبيه» تحت.",
                command == null ? "" : command);
        Store.log(this, "كلمة التنبيه اتسمعت وفتحت اللايف");
        Intent open = new Intent(this, MainActivity.class)
                .putExtra(EXTRA_WAKE, true)
                .putExtra(EXTRA_COMMAND, command == null ? "" : command)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        try {
            startActivity(open);
        } catch (Exception e) {
            // Background-launch restrictions: the updated
            // notification above carries the command, one tap
            // opens live. Never crash the listener for this.
            Store.log(this, "اللايف ما فتحش من الخلفية، الإشعار جاهز بالطلب");
        }
    }

    private void cancelListening() {
        listening = false;
        handler.removeCallbacks(pendingWake);
        pendingCommand = null;
        if (recognizer != null) {
            try { recognizer.cancel(); } catch (Exception ignored) {}
        }
    }

    private void destroyRecognizer() {
        cancelListening();
        if (recognizer != null) {
            try { recognizer.destroy(); } catch (Exception ignored) {}
            recognizer = null;
        }
    }

    /** Returns the request after the wake phrase, "" for the phrase alone,
     *  or null when the phrase is absent. */
    static String commandAfterWakePhrase(String heard) {
        List<String> tokens = tokens(heard);
        String[][] phrases = {
                // New X AI phrase (tokens are normalised: إكس -> اكس).
                {"اكس", "ايه", "اي"},
                {"اكس", "اي", "اي"},
                {"اكس", "ايه", "ايه"},
                {"اكس", "اياي"},
                {"ايكس", "ايه", "اي"},
                {"ايكس", "اي", "اي"},
                {"اكس", "اي", "ايه"},
                {"اكساي"},
                {"xai"},
                {"اكس", "ai"},
                {"x", "ai"},
                // Legacy YOUSSEF AI phrase, kept for compatibility.
                {"يوسف", "ايه", "اي"},
                {"يوسف", "اي", "اي"},
                {"يوسف", "ايه", "ايه"},
                {"يوسف", "اياي"},
                {"يوسف", "ai"},
                {"youssef", "ai"},
                {"yousef", "ai"},
                {"yusuf", "ai"},
                {"youssef", "اي"},
        };
        for (int start = 0; start < tokens.size(); start++) {
            for (String[] phrase : phrases) {
                if (start + phrase.length > tokens.size()) continue;
                boolean matches = true;
                for (int i = 0; i < phrase.length; i++) {
                    if (!phrase[i].equals(tokens.get(start + i))) {
                        matches = false;
                        break;
                    }
                }
                if (!matches) continue;
                List<String> rest = tokens.subList(
                        start + phrase.length, tokens.size());
                String command = String.join(" ", rest).trim();
                command = command.replaceFirst(
                        "^(لو سمحت|من فضلك|please)\\s+", "");
                return command;
            }
        }
        return null;
    }

    static List<String> tokens(String value) {
        String normalized = value == null ? "" : value.toLowerCase();
        normalized = normalized.replaceAll("[\\u064B-\\u0652\\u0640]", "");
        normalized = normalized
                .replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا')
                .replace('ؤ', 'و').replace('ئ', 'ي').replace('ى', 'ي')
                .replace('ة', 'ه');
        normalized = normalized.replaceAll("[^\\p{L}\\p{N}]+", " ").trim();
        List<String> out = new ArrayList<>();
        if (!normalized.isEmpty()) {
            for (String token : normalized.split("\\s+")) out.add(token);
        }
        return out;
    }
}
