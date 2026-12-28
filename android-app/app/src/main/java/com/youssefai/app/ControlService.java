package com.youssefai.app;

import android.accessibilityservice.AccessibilityService;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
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
 * at any moment. No game-play automation is implemented: protected
 * games (eFootball) can be opened only — automated taps/typing inside
 * them are refused here, on-device, whatever the server sends, so the
 * account is never put at ban/protection risk and independent play is
 * never claimed.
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
    private volatile long lastCommandAtMs;
    private String lastLoggedError = "";

    @Override public void onAccessibilityEvent(AccessibilityEvent event) {}
    @Override public void onInterrupt() {}

    @Override protected void onServiceConnected() {
        super.onServiceConnected();
        Store.log(this, "خدمة التحكم اتفعّلت بإذنك");
        running = true;
        // onServiceConnected can fire again (OEM rebinds); never run
        // two poll workers racing the same command queue.
        if (worker == null || !worker.isAlive()) {
            worker = new Thread(this::loop, "youssef-companion-poll");
            worker.setDaemon(true);
            worker.start();
        }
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

    private boolean hasUsableNetwork() {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    getSystemService(CONNECTIVITY_SERVICE);
            if (cm == null) return true;
            Network network = cm.getActiveNetwork();
            if (network == null) return false;
            NetworkCapabilities caps = cm.getNetworkCapabilities(network);
            return caps != null && caps.hasCapability(
                    NetworkCapabilities.NET_CAPABILITY_INTERNET);
        } catch (Exception e) {
            return true;
        }
    }

    private boolean isMeteredNetwork() {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    getSystemService(CONNECTIVITY_SERVICE);
            if (cm == null) return false;
            Network network = cm.getActiveNetwork();
            NetworkCapabilities caps = network == null ? null
                    : cm.getNetworkCapabilities(network);
            return caps == null || !caps.hasCapability(
                    NetworkCapabilities.NET_CAPABILITY_NOT_METERED);
        } catch (Exception e) {
            return false;
        }
    }

    private void loop() {
        long backoffMs = 4000;
        while (running) {
            try {
                boolean active = Store.paired(this) && !Store.stopped(this);
                if (active) {
                    if (!Api.isValidServer(Store.server(this))) {
                        logOnce("مفيش رابط سيرفر HTTPS صالح للتحكم؛ "
                                + "ظبطه من الإعدادات");
                        Thread.sleep(30000);
                        continue;
                    }
                    if (!hasUsableNetwork()) {
                        // No network: do not burn battery/data polling
                        // a dead connection every few seconds.
                        Thread.sleep(15000);
                        continue;
                    }
                    pollOnce();
                }
                backoffMs = 4000;
                lastLoggedError = "";
                // Adaptive cadence: snappy right after a command (a
                // multi-step request is probably coming), calm when
                // idle so the service is cheap all day.
                long sinceCommand = System.currentTimeMillis()
                        - lastCommandAtMs;
                Thread.sleep(!active ? 10000
                        : sinceCommand < 60000 ? 2500
                        : isMeteredNetwork() ? 7000 : 3500);
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                // Exponential backoff (4s -> 45s cap) and no repeated
                // identical log lines while the network is down.
                logOnce("خطأ اتصال: " + safe(e));
                try { Thread.sleep(backoffMs); }
                catch (InterruptedException ie) { return; }
                backoffMs = Math.min(45000, backoffMs * 2);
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
            JSONObject command = commands.optJSONObject(i);
            if (command == null) continue;
            String id = command.optString("id");
            if (id.isEmpty() || id.length() > 128 || seen.contains(id)) continue;
            // Persisted replay guard: survives service/process death,
            // so a lost ack can never re-execute a sensitive command.
            if (Store.markCommandSeen(this, id)) continue;
            seen.add(id);
            lastCommandAtMs = System.currentTimeMillis();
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
        String kind = type == null ? "" : type;
        if (("tap_text".equals(kind) || "type_text".equals(kind)
                || "send_message".equals(kind))
                && (targetsProtectedGame(payload)
                        || foregroundIsProtectedGame())) {
            throw new IllegalStateException(
                    "eFootball بيفتح بس من هنا؛ التنقل واللعب جواه بإيدك "
                    + "انت، عشان حماية حسابك من الحظر. مش هنعمل "
                    + "دوسات أو كتابة آلية جوه اللعبة.");
        }
        switch (kind) {
            case "open_app": {
                String opened = openApp(payload.optString("package"),
                        payload.optString("app"));
                return "اتفتح التطبيق: " + opened
                        + (isProtectedGameName(opened)
                                || targetsProtectedGame(payload)
                                ? " — فتح بس؛ التنقل واللعب جواه بإيدك، "
                                        + "مش لعب مستقل من X AI."
                                : "");
            }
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
            case "observe_screen":
                return observeScreen();
            case "scroll":
                if (!scroll(payload.optString("direction"))) {
                    throw new IllegalStateException("التمرير مش متاح على الشاشة دي");
                }
                return "اتمرر";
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
        sleep(1100);
        return shown;
    }

    /** eFootball by spoken/typed name, in any spelling we accept. */
    private static boolean isProtectedGameName(String value) {
        if (value == null) return false;
        String v = value.toLowerCase(java.util.Locale.ROOT)
                .replaceAll("[^\\p{L}\\p{N}]+", "");
        return v.contains("efootball") || v.contains("ايفوتبول")
                || v.contains("إي فوتبول".replace(" ", ""));
    }

    private boolean targetsProtectedGame(JSONObject payload) {
        return isProtectedGameName(payload.optString("app"))
                || isProtectedGameName(payload.optString("package"));
    }

    /** True when a protected game is the foreground window, judged
     *  by its installed label (never a guessed package name). */
    private boolean foregroundIsProtectedGame() {
        try {
            AccessibilityNodeInfo root = getRootInActiveWindow();
            if (root == null || root.getPackageName() == null) {
                return false;
            }
            String pkg = root.getPackageName().toString();
            if (pkg.equals(getPackageName())) return false;
            PackageManager pm = getPackageManager();
            ApplicationInfo info = pm.getApplicationInfo(pkg, 0);
            return isProtectedGameName(
                    pm.getApplicationLabel(info).toString());
        } catch (Exception e) {
            return false;
        }
    }

    /** Read-only screen understanding: visible labels + bounds.
     *  No tap is performed, so it is safe inside eFootball menus;
     *  the server classifies the screen and stops before matches. */
    private String observeScreen() throws Exception {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("الشاشة مش ظاهرة");
        JSONArray labels = new JSONArray();
        collectLabels(root, labels, new int[]{0}, 0,
                new LinkedHashSet<>());
        JSONObject out = new JSONObject();
        out.put("package", root.getPackageName() == null ? ""
                : root.getPackageName().toString());
        android.util.DisplayMetrics metrics =
                getResources().getDisplayMetrics();
        out.put("screen", new JSONObject()
                .put("width", metrics.widthPixels)
                .put("height", metrics.heightPixels));
        out.put("observed_at_ms", System.currentTimeMillis());
        // Never truncate mid-JSON (the old code cut the string at
        // 3500 chars and produced unparseable output): drop whole
        // trailing labels until it fits, and say so.
        boolean truncated = false;
        out.put("labels", labels);
        while (out.toString().length() > 3500 && labels.length() > 0) {
            labels.remove(labels.length() - 1);
            truncated = true;
        }
        out.put("truncated", truncated);
        return out.toString();
    }

    private void collectLabels(AccessibilityNodeInfo node,
                               JSONArray labels, int[] visited, int depth,
                               Set<String> seenLabels) {
        if (++visited[0] > 1500 || depth > 48 || labels.length() >= 120) return;
        if (node.isVisibleToUser()) {
            CharSequence text = node.getText();
            CharSequence desc = node.getContentDescription();
            String label = text != null && !text.toString().trim().isEmpty()
                    ? text.toString().trim()
                    : desc == null ? "" : desc.toString().trim();
            if (!label.isEmpty() && label.length() <= 120) {
                android.graphics.Rect bounds = new android.graphics.Rect();
                node.getBoundsInScreen(bounds);
                // Dedupe identical label+bounds (lists repeat headers);
                // keep same label at different places (ambiguity info).
                String key = label + "@" + bounds.left + "," + bounds.top
                        + "," + bounds.right + "," + bounds.bottom;
                if (seenLabels.add(key)) {
                    try {
                        labels.put(new JSONObject().put("label", label)
                                .put("clickable", node.isClickable())
                                .put("enabled", node.isEnabled())
                                .put("scrollable", node.isScrollable())
                                .put("editable", node.isEditable())
                                .put("bounds", new JSONArray()
                                        .put(bounds.left).put(bounds.top)
                                        .put(bounds.right).put(bounds.bottom)));
                    } catch (Exception ignored) {}
                }
            }
        }
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) collectLabels(child, labels, visited, depth + 1, seenLabels);
        }
    }

    private boolean scroll(String direction) {
        if (foregroundIsProtectedGame()) return false;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        int action = "up".equals(direction)
                ? AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD
                : AccessibilityNodeInfo.ACTION_SCROLL_FORWARD;
        return scrollNode(root, action, new int[]{0}, 0);
    }

    private boolean scrollNode(AccessibilityNodeInfo node, int action,
                               int[] visited, int depth) {
        if (++visited[0] > 1500 || depth > 48) return false;
        if (node.isScrollable() && node.isVisibleToUser()
                && node.performAction(action)) return true;
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null && scrollNode(child, action, visited, depth + 1)) {
                return true;
            }
        }
        return false;
    }

    private String sendMessage(JSONObject payload) throws Exception {
        // The server released this only after the owner confirmed the exact
        // contact and text. Still verify each screen step; abort on mismatch.
        openApp(payload.optString("package"), payload.optString("app"));
        requireNotStopped();
        String contact = payload.optString("contact");
        if (!tapText(contact)) throw new IllegalStateException("مش لاقي المحادثة: " + contact);
        sleep(900);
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
        String wanted = text.trim();
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        List<AccessibilityNodeInfo> nodes =
                root.findAccessibilityNodeInfosByText(wanted);
        // Exact visible match first: findAccessibilityNodeInfosByText
        // also returns substring hits, and tapping the wrong contact
        // ("محمد" vs "محمد علي") is the failure that matters here.
        java.util.List<AccessibilityNodeInfo> exact =
                new java.util.ArrayList<>();
        for (AccessibilityNodeInfo node : nodes) {
            CharSequence label = node.getText();
            if (label != null && wanted.equalsIgnoreCase(
                    label.toString().trim()) && node.isVisibleToUser()) {
                exact.add(node);
            }
        }
        // Ambiguous exact matches (two "محمد" rows): tapping either
        // could hit the wrong target, so refuse and let the owner
        // disambiguate instead of guessing.
        if (exact.size() > 1) return false;
        if (exact.size() == 1 && click(exact.get(0))) return true;
        for (AccessibilityNodeInfo node : nodes) {
            if (node.isVisibleToUser() && click(node)) return true;
        }
        return tapDescription(wanted);
    }

    private boolean tapDescription(String description) {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        return root != null && findAndClick(root, description,
                new int[]{0}, 0);
    }

    private boolean findAndClick(AccessibilityNodeInfo node,
                                 String description, int[] visited,
                                 int depth) {
        // Bounded walk (count and depth): a huge/recursive
        // accessibility tree must not spin or stack-overflow the
        // service thread.
        if (++visited[0] > 2500 || depth > 64) return false;
        CharSequence desc = node.getContentDescription();
        if (desc != null && desc.toString().trim()
                .equalsIgnoreCase(description)
                && node.isVisibleToUser() && click(node)) return true;
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null && findAndClick(child, description,
                    visited, depth + 1)) {
                return true;
            }
        }
        return false;
    }

    private boolean click(AccessibilityNodeInfo node) {
        AccessibilityNodeInfo current = node;
        for (int depth = 0; current != null && depth < 32; depth++) {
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
        // Prefer the field the user/app already focused (the message
        // box), never the first editable on screen (often search).
        AccessibilityNodeInfo focused = root.findFocus(
                AccessibilityNodeInfo.FOCUS_INPUT);
        AccessibilityNodeInfo target = focused != null
                && focused.isEditable() && focused.isEnabled()
                && focused.isVisibleToUser()
                ? focused : findEditable(root, new int[]{0}, 0);
        if (target == null) return false;
        target.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
        Bundle args = new Bundle();
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text);
        return target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
    }

    private AccessibilityNodeInfo findEditable(AccessibilityNodeInfo node,
                                               int[] visited, int depth) {
        if (++visited[0] > 2500 || depth > 64) return null;
        if (node.isEditable() && node.isEnabled()
                && node.isVisibleToUser()) return node;
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) {
                AccessibilityNodeInfo found = findEditable(child, visited,
                        depth + 1);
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
