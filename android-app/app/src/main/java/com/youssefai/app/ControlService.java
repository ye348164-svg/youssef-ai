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

import java.util.HashSet;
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
    private volatile boolean running;
    private Thread worker;
    private final Set<String> seen = new HashSet<>();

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

    private void loop() {
        while (running) {
            try {
                if (Store.paired(this) && !Store.stopped(this)) pollOnce();
                Thread.sleep(3000);
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                Store.log(this, "خطأ اتصال: " + safe(e));
                try { Thread.sleep(8000); } catch (InterruptedException ie) { return; }
            }
        }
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
        for (int i = 0; i < commands.length(); i++) {
            if (Store.stopped(this)) return;
            JSONObject command = commands.getJSONObject(i);
            String id = command.optString("id");
            if (id.isEmpty() || seen.contains(id)) continue;
            seen.add(id);
            boolean ok;
            String detail;
            try {
                if (command.optDouble("expires_at") * 1000 < System.currentTimeMillis()) {
                    throw new IllegalStateException("الأمر خلصت صلاحيته وما اتنفذش");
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
            Api.post(server, "/api/phone/ack", ack, token);
        }
    }

    private String execute(String type, JSONObject payload) throws Exception {
        switch (type) {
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
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        startActivity(intent);
        sleep(1800);
        return shown;
    }

    private String sendMessage(JSONObject payload) throws Exception {
        // The server released this only after the owner confirmed the exact
        // contact and text. Still verify each screen step; abort on mismatch.
        openApp(payload.optString("package"), payload.optString("app"));
        String contact = payload.optString("contact");
        if (!tapText(contact)) throw new IllegalStateException("مش لاقي المحادثة: " + contact);
        sleep(1200);
        if (!typeText(payload.optString("text"))) {
            throw new IllegalStateException("مكان كتابة الرسالة مش ظاهر");
        }
        sleep(600);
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

    private static void sleep(long ms) throws InterruptedException { Thread.sleep(ms); }
    private static String safe(Exception e) {
        String message = e.getMessage();
        return message == null ? e.getClass().getSimpleName() : message;
    }
}
