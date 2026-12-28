package com.youssefai.app;

import android.accessibilityservice.AccessibilityService;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * Executes only commands the server releases for this paired device.
 * Sensitive commands (type/send) reach this app only after the owner
 * confirmed that exact action on the server. The owner can stop control
 * here, unpair, or revoke the Accessibility permission in Android settings
 * at any moment. No game-play automation is implemented.
 */
public class ControlService extends AccessibilityService {
    private static final int MAX_SEEN_COMMANDS = 200;
    private static final int MAX_COMMANDS_PER_POLL = 20;
    private static final int MAX_TEXT_CHARS = 4000;
    private volatile boolean running;
    private Thread worker;
    // Bounded replay memory: oldest ids fall out instead of growing
    // for the whole life of the accessibility service.
    private final Set<String> seen = new LinkedHashSet<>();
    private String lastLoggedError = "";

    @Override public void onAccessibilityEvent(AccessibilityEvent event) {}
    @Override public void onInterrupt() {}

    @Override protected void onServiceConnected() {
        super.onServiceConnected();
        Store.log(this, "خدمة التحكم اتفعّلت بإذنك");
        running = true;
        worker = new Thread(this::loop, "youssef-companion-poll");
        worker.setDaemon(true);
        worker.start();
    }

    @Override public boolean onUnbind(Intent intent) {
        running = false;
        if (worker != null) worker.interrupt();
        Store.log(this, "خدمة التحكم اتوقفت");
        return super.onUnbind(intent);
    }

    @Override public void onDestroy() {
        running = false;
        if (worker != null) worker.interrupt();
        super.onDestroy();
    }

    /** True the instant the owner taps stop (persisted with commit()). */
    private boolean stopRequested() {
        return !running || Store.stopped(this);
    }

    private void requireNotStopped() {
        if (stopRequested()) {
            throw new IllegalStateException(
                    "الإيقاف الفوري شغال، الأمر ما اتنفذش");
        }
    }

    private void loop() {
        long backoffMs = 3000;
        while (running) {
            try {
                if (Store.paired(this) && !Store.stopped(this)) {
                    if (!Api.isValidServer(Store.server(this))) {
                        logOnce("مفيش رابط سيرفر HTTPS صالح للتحكم؛ "
                                + "ظبطه من الإعدادات");
                        Thread.sleep(30000);
                        continue;
                    }
                    pollOnce();
                }
                backoffMs = 3000;
                lastLoggedError = "";
                Thread.sleep(3000);
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                // Exponential backoff (3s -> 30s cap) and no repeated
                // identical log lines while the network is down.
                logOnce("خطأ اتصال: " + safe(e));
                try { Thread.sleep(backoffMs); }
                catch (InterruptedException ie) { return; }
                backoffMs = Math.min(30000, backoffMs * 2);
            }
        }
    }

    private void logOnce(String message) {
        if (message.equals(lastLoggedError)) return;
        lastLoggedError = message;
        Store.log(this, message);
    }

    private void pollOnce() throws Exception {
        String server = Store.server(this);
        String token = Store.token(this);
        JSONObject reply = Api.get(server, "/api/phone/poll", token);
        if (reply.optBoolean("stopped")) {
            Store.log(this, "السيرفر موقّف التحكم بزر الإيقاف");
            return;
        }
        JSONArray commands = reply.optJSONArray("commands");
        if (commands == null) return;
        int limit = Math.min(commands.length(), MAX_COMMANDS_PER_POLL);
        for (int i = 0; i < limit; i++) {
            if (stopRequested()) {
                Store.log(this, "الإيقاف الفوري وقف تنفيذ باقي الأوامر");
                return;
            }
            JSONObject command = commands.getJSONObject(i);
            String id = command.optString("id");
            if (id.isEmpty() || id.length() > 128 || seen.contains(id)) continue;
            seen.add(id);
            while (seen.size() > MAX_SEEN_COMMANDS) {
                java.util.Iterator<String> it = seen.iterator();
                it.next();
                it.remove();
            }
            boolean ok;
            String detail;
            try {
                requireNotStopped();
                double expiresAt = command.optDouble("expires_at", 0);
                long now = System.currentTimeMillis();
                if (expiresAt <= 0 || expiresAt * 1000 < now) {
                    throw new IllegalStateException("الأمر خلصت صلاحيته وما اتنفذش");
                }
                if (expiresAt * 1000 > now + 10 * 60 * 1000L) {
                    throw new IllegalStateException("صلاحية الأمر مش منطقية وما اتنفذش");
                }
                detail = execute(command.optString("type"),
                        command.optJSONObject("payload") == null
                                ? new JSONObject() : command.getJSONObject("payload"));
                ok = true;
            } catch (Exception e) {
                ok = false;
                detail = safe(e);
            }
            Store.log(this, command.optString("type") + ": " + detail);
            JSONObject ack = new JSONObject()
                    .put("command_id", id).put("ok", ok).put("detail", detail);
            try {
                Api.post(server, "/api/phone/ack", ack, token);
            } catch (Exception ackError) {
                // The command already ran (or was refused) exactly once;
                // a lost ack must never make us execute it again.
                Store.log(this, "تأكيد التنفيذ ما وصلش للسيرفر: "
                        + safe(ackError));
            }
        }
    }

    private String execute(String type, JSONObject payload) throws Exception {
        requireNotStopped();
        String text = payload.optString("text");
        if (text.length() > MAX_TEXT_CHARS
                || payload.optString("contact").length() > 200
                || payload.optString("app").length() > 200
                || payload.optString("package").length() > 200) {
            throw new IllegalStateException("بيانات الأمر أكبر من الحد المسموح");
        }
        switch (type == null ? "" : type) {
            case "open_app":
                return "اتفتح التطبيق: " + openApp(
                        payload.optString("package"), payload.optString("app"));
            case "back":
                if (!performGlobalAction(GLOBAL_ACTION_BACK)) throw new IllegalStateException("رجوع فشل");
                return "رجوع";
            case "home":
                if (!performGlobalAction(GLOBAL_ACTION_HOME)) throw new IllegalStateException("الشاشة الرئيسية فشلت");
                return "الشاشة الرئيسية";
            case "tap_text":
                if (!tapText(payload.optString("text"))) {
                    throw new IllegalStateException("مش لاقي على الشاشة: " + payload.optString("text"));
                }
                return "اتداس: " + payload.optString("text");
            case "type_text":
                if (!typeText(payload.optString("text"))) {
                    throw new IllegalStateException("مفيش مكان كتابة مفتوح");
                }
                return "اتكتب النص المؤكد";
            case "send_message":
                return sendMessage(payload);
            default:
                throw new IllegalStateException("أمر مش معروف: " + type);
        }
    }

    private String openApp(String pkg, String label) throws Exception {
        PackageManager pm = getPackageManager();
        String target = pkg == null ? "" : pkg.trim();
        Intent intent = target.isEmpty() ? null : pm.getLaunchIntentForPackage(target);
        String shown = label == null || label.trim().isEmpty() ? target : label.trim();
        if (intent == null) {
            // Any launchable app installed on this phone, by Arabic or
            // English name, transliteration, partial name, or close spelling.
            InstalledApps.Match match = InstalledApps.resolve(this, label);
            if (match == null && !target.isEmpty()) {
                match = InstalledApps.resolve(this, target);
            }
            if (match == null) {
                throw new IllegalStateException(
                        "التطبيق مش موجود على التليفون أو اسمه مختلف: " + shown);
            }
            target = match.packageName;
            shown = match.label;
            intent = pm.getLaunchIntentForPackage(target);
            if (intent == null) {
                throw new IllegalStateException("التطبيق ده ما بيفتحش من بره: " + shown);
            }
        } else {
            try {
                ApplicationInfo info = pm.getApplicationInfo(target, 0);
                shown = pm.getApplicationLabel(info).toString();
            } catch (Exception ignored) {}
        }
        requireNotStopped();
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        startActivity(intent);
        sleep(1800);
        return shown;
    }

    private String sendMessage(JSONObject payload) throws Exception {
        // The server released this only after the owner confirmed the exact
        // contact and text. Still verify each screen step; abort on mismatch.
        openApp(payload.optString("package"), payload.optString("app"));
        requireNotStopped();
        String contact = payload.optString("contact");
        if (!tapText(contact)) throw new IllegalStateException("مش لاقي المحادثة: " + contact);
        sleep(1200);
        requireNotStopped();
        if (!typeText(payload.optString("text"))) {
            throw new IllegalStateException("مكان كتابة الرسالة مش ظاهر");
        }
        sleep(600);
        // Last check before the irreversible tap: stop means stop.
        requireNotStopped();
        if (!tapText("Send") && !tapText("إرسال") && !tapDescription("Send")) {
            throw new IllegalStateException("زرار الإرسال مش ظاهر؛ الرسالة اتكتبت وما اتبعتتش");
        }
        return "اتبعتت الرسالة المؤكدة لـ" + contact;
    }

    private boolean tapText(String text) {
        if (text == null || text.trim().isEmpty()) return false;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        List<AccessibilityNodeInfo> nodes = root.findAccessibilityNodeInfosByText(text.trim());
        for (AccessibilityNodeInfo node : nodes) if (click(node)) return true;
        return tapDescription(text.trim());
    }

    private boolean tapDescription(String description) {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        return root != null && findAndClick(root, description);
    }

    private boolean findAndClick(AccessibilityNodeInfo node, String description) {
        CharSequence desc = node.getContentDescription();
        if (desc != null && desc.toString().equalsIgnoreCase(description) && click(node)) return true;
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null && findAndClick(child, description)) return true;
        }
        return false;
    }

    private boolean click(AccessibilityNodeInfo node) {
        AccessibilityNodeInfo current = node;
        while (current != null) {
            if (current.isClickable() && current.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                return true;
            }
            current = current.getParent();
        }
        return false;
    }

    private boolean typeText(String text) {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        AccessibilityNodeInfo target = findEditable(root);
        if (target == null) return false;
        target.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
        Bundle args = new Bundle();
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        return target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
    }

    private AccessibilityNodeInfo findEditable(AccessibilityNodeInfo node) {
        if (node.isEditable() && node.isEnabled()) return node;
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) {
                AccessibilityNodeInfo found = findEditable(child);
                if (found != null) return found;
            }
        }
        return null;
    }

    /** Sleep in slices so the kill switch interrupts a command fast. */
    private void sleep(long ms) throws InterruptedException {
        long remaining = ms;
        while (remaining > 0) {
            requireNotStopped();
            long slice = Math.min(200, remaining);
            Thread.sleep(slice);
            remaining -= slice;
        }
        requireNotStopped();
    }
    private static String safe(Exception e) {
        String message = e.getMessage();
        return message == null ? e.getClass().getSimpleName() : message;
    }
}
