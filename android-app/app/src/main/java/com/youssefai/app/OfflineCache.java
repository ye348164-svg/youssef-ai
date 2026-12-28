package com.youssefai.app;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Offline cache: conversation list, messages per conversation and a
 * queue of text messages written with no connection. Everything is
 * local JSON in private preferences, capped so it cannot grow forever,
 * and wiped on logout. Pending messages are flushed by MainActivity
 * when connectivity returns.
 */
final class OfflineCache {
    private static final String PREFS = "xai_offline_cache";
    private static final int MAX_MESSAGES_PER_CONVERSATION = 160;
    private static final int MAX_CONVERSATIONS = 120;
    private static final int MAX_PENDING = 50;
    private static final int MAX_PENDING_TEXT_CHARS = 8000;
    private static final int MAX_MESSAGE_CHARS = 20000;
    // Byte caps as well as row caps: 200 huge messages must not turn
    // private preferences into an unbounded store.
    private static final int MAX_CONVERSATIONS_BYTES = 384 * 1024;
    private static final int MAX_MESSAGES_BYTES = 768 * 1024;

    private OfflineCache() {}

    // pendingCount() is read on every connectivity/subtitle update on
    // the UI thread; parsing the queue JSON each time is wasted work.
    // All mutations below are synchronized and keep this in step.
    private static volatile int cachedPendingCount = -1;

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static synchronized void clear(Context c) {
        cachedPendingCount = 0;
        prefs(c).edit().clear().apply();
    }

    // ------------------------------------------------ conversation list
    static synchronized void saveConversations(Context c, JSONArray rows) {
        if (rows == null) return;
        JSONArray capped = new JSONArray();
        // Track the size incrementally: serialising the whole array
        // after every row is O(n^2) work on the phone.
        int approxBytes = 2;
        for (int i = 0; i < rows.length()
                && capped.length() < MAX_CONVERSATIONS; i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row == null) continue;
            int rowBytes = row.toString().length() + 1;
            if (approxBytes + rowBytes > MAX_CONVERSATIONS_BYTES) break;
            approxBytes += rowBytes;
            capped.put(row);
        }
        prefs(c).edit().putString("conversations", capped.toString()).apply();
    }

    static JSONArray conversations(Context c) {
        try {
            String raw = prefs(c).getString("conversations", "");
            return raw.isEmpty() ? null : new JSONArray(raw);
        } catch (Exception e) { return null; }
    }

    /** Rename in the cached list so the UI is right even offline. */
    static synchronized void renameConversation(Context c, long id,
                                                String title) {
        JSONArray rows = conversations(c);
        if (rows == null) return;
        for (int i = 0; i < rows.length(); i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row != null && row.optLong("id", 0) == id) {
                try { row.put("title", title); } catch (Exception ignored) {}
            }
        }
        prefs(c).edit().putString("conversations", rows.toString()).apply();
    }

    /** Drop a deleted conversation and its cached messages. */
    static synchronized void deleteConversation(Context c, long id) {
        JSONArray rows = conversations(c);
        JSONArray kept = new JSONArray();
        if (rows != null) {
            for (int i = 0; i < rows.length(); i++) {
                JSONObject row = rows.optJSONObject(i);
                if (row != null && row.optLong("id", 0) != id) kept.put(row);
            }
        }
        prefs(c).edit().putString("conversations", kept.toString())
                .remove("messages_" + id).apply();
    }

    // ------------------------------------------------------- messages
    static synchronized void saveMessages(Context c, long conversationId, JSONArray rows) {
        if (conversationId <= 0 || rows == null) return;
        // Walk newest-first accumulating size once, then keep the
        // newest slice that fits both caps (no repeated serialising).
        int start = Math.max(0, rows.length() - MAX_MESSAGES_PER_CONVERSATION);
        int approxBytes = 2;
        int keepFrom = rows.length();
        for (int i = rows.length() - 1; i >= start; i--) {
            JSONObject row = rows.optJSONObject(i);
            if (row == null) continue;
            int rowBytes = row.toString().length() + 1;
            if (approxBytes + rowBytes > MAX_MESSAGES_BYTES
                    && keepFrom < rows.length()) break;
            approxBytes += rowBytes;
            keepFrom = i;
        }
        JSONArray capped = new JSONArray();
        for (int i = keepFrom; i < rows.length(); i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row != null) capped.put(row);
        }
        prefs(c).edit().putString("messages_" + conversationId,
                capped.toString()).apply();
    }

    static JSONArray messages(Context c, long conversationId) {
        if (conversationId <= 0) return null;
        try {
            String raw = prefs(c).getString("messages_" + conversationId, "");
            return raw.isEmpty() ? null : new JSONArray(raw);
        } catch (Exception e) { return null; }
    }

    /** Append one message, skipping an exact repeat of the last one. */
    static synchronized void appendMessage(Context c, long conversationId,
                              String role, String content) {
        if (conversationId <= 0 || content == null || content.isEmpty()) return;
        if (content.length() > MAX_MESSAGE_CHARS) {
            content = content.substring(0, MAX_MESSAGE_CHARS);
        }
        JSONArray rows = messages(c, conversationId);
        if (rows == null) rows = new JSONArray();
        JSONObject last = rows.length() == 0 ? null
                : rows.optJSONObject(rows.length() - 1);
        if (last != null && role.equals(last.optString("role"))
                && content.equals(last.optString("content"))) return;
        try {
            rows.put(new JSONObject().put("role", role).put("content", content));
        } catch (Exception ignored) { return; }
        saveMessages(c, conversationId, rows);
    }

    // ------------------------------------------------ pending queue
    static synchronized JSONArray pending(Context c) {
        try {
            String raw = prefs(c).getString("pending", "");
            JSONArray queue = raw.isEmpty()
                    ? new JSONArray() : new JSONArray(raw);
            cachedPendingCount = queue.length();
            return queue;
        } catch (Exception e) {
            cachedPendingCount = 0;
            return new JSONArray();
        }
    }

    static int pendingCount(Context c) {
        int hit = cachedPendingCount;
        return hit >= 0 ? hit : pending(c).length();
    }

    /** Queue a text message; returns false when the queue is full. */
    static synchronized boolean queuePending(Context c, String text, long conversationId) {
        if (text == null || text.trim().isEmpty()
                || text.length() > MAX_PENDING_TEXT_CHARS) return false;
        JSONArray queue = pending(c);
        if (queue.length() >= MAX_PENDING) return false;
        // Same text for the same conversation already queued: keep one.
        for (int i = 0; i < queue.length(); i++) {
            JSONObject item = queue.optJSONObject(i);
            if (item != null && text.equals(item.optString("text"))
                    && conversationId == item.optLong("conversation_id", 0)) {
                return true;
            }
        }
        try {
            queue.put(new JSONObject()
                    .put("id", System.currentTimeMillis() + "-" + queue.length())
                    .put("text", text)
                    .put("conversation_id", conversationId)
                    .put("attempts", 0)
                    .put("next_retry_at", 0L)
                    .put("ts", System.currentTimeMillis()));
        } catch (Exception e) { return false; }
        prefs(c).edit().putString("pending", queue.toString()).apply();
        cachedPendingCount = queue.length();
        return true;
    }

    /**
     * Record a failed flush of the head item with exponential backoff
     * (15s doubling, capped at 5 minutes) so a dead connection is not
     * hammered on every resume/connectivity blip.
     */
    static synchronized void markPendingFailed(Context c, String id) {
        JSONArray queue = pending(c);
        for (int i = 0; i < queue.length(); i++) {
            JSONObject item = queue.optJSONObject(i);
            if (item == null || !id.equals(item.optString("id"))) continue;
            int attempts = item.optInt("attempts", 0) + 1;
            long delay = Math.min(300000L,
                    15000L << Math.min(attempts - 1, 5));
            try {
                item.put("attempts", attempts)
                        .put("next_retry_at",
                                System.currentTimeMillis() + delay);
            } catch (Exception ignored) {}
            break;
        }
        prefs(c).edit().putString("pending", queue.toString()).apply();
    }

    /** User tapped retry: make every queued message due right now. */
    static synchronized void retryPendingNow(Context c) {
        JSONArray queue = pending(c);
        for (int i = 0; i < queue.length(); i++) {
            JSONObject item = queue.optJSONObject(i);
            if (item == null) continue;
            try {
                item.put("attempts", 0).put("next_retry_at", 0L);
            } catch (Exception ignored) {}
        }
        prefs(c).edit().putString("pending", queue.toString()).apply();
    }

    /** Cheap change detector for a message list (count + last rows),
     *  so a refresh that changed content re-renders and an identical
     *  one does not rebuild every bubble. */
    static String messagesSignature(JSONArray rows) {
        if (rows == null) return "0";
        StringBuilder sig = new StringBuilder()
                .append(rows.length()).append(':');
        for (int i = Math.max(0, rows.length() - 3); i < rows.length(); i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row == null) continue;
            String content = row.optString("content", "");
            sig.append(row.optString("role", "")).append('/')
                    .append(content.length()).append('/')
                    .append(content.hashCode()).append(';');
        }
        return sig.toString();
    }

    static boolean pendingDue(JSONObject item) {
        return item == null
                || item.optLong("next_retry_at", 0L) <= System.currentTimeMillis();
    }

    static synchronized void removePending(Context c, String id) {
        JSONArray queue = pending(c);
        JSONArray kept = new JSONArray();
        for (int i = 0; i < queue.length(); i++) {
            JSONObject item = queue.optJSONObject(i);
            if (item != null && !id.equals(item.optString("id"))) kept.put(item);
        }
        prefs(c).edit().putString("pending", kept.toString()).apply();
        cachedPendingCount = kept.length();
    }
}
