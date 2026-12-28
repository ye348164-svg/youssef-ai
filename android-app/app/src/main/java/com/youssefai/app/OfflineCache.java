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
    private static final int MAX_MESSAGES_PER_CONVERSATION = 200;
    private static final int MAX_PENDING = 50;

    private OfflineCache() {}

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static void clear(Context c) { prefs(c).edit().clear().apply(); }

    // ------------------------------------------------ conversation list
    static void saveConversations(Context c, JSONArray rows) {
        if (rows == null) return;
        prefs(c).edit().putString("conversations", rows.toString()).apply();
    }

    static JSONArray conversations(Context c) {
        try {
            String raw = prefs(c).getString("conversations", "");
            return raw.isEmpty() ? null : new JSONArray(raw);
        } catch (Exception e) { return null; }
    }

    // ------------------------------------------------------- messages
    static void saveMessages(Context c, long conversationId, JSONArray rows) {
        if (conversationId <= 0 || rows == null) return;
        JSONArray capped = rows;
        if (rows.length() > MAX_MESSAGES_PER_CONVERSATION) {
            capped = new JSONArray();
            for (int i = rows.length() - MAX_MESSAGES_PER_CONVERSATION;
                    i < rows.length(); i++) {
                capped.put(rows.optJSONObject(i));
            }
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
    static void appendMessage(Context c, long conversationId,
                              String role, String content) {
        if (conversationId <= 0 || content == null || content.isEmpty()) return;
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
    static JSONArray pending(Context c) {
        try {
            String raw = prefs(c).getString("pending", "");
            return raw.isEmpty() ? new JSONArray() : new JSONArray(raw);
        } catch (Exception e) { return new JSONArray(); }
    }

    static int pendingCount(Context c) { return pending(c).length(); }

    /** Queue a text message; returns false when the queue is full. */
    static boolean queuePending(Context c, String text, long conversationId) {
        JSONArray queue = pending(c);
        if (queue.length() >= MAX_PENDING) return false;
        try {
            queue.put(new JSONObject()
                    .put("id", System.currentTimeMillis() + "-" + queue.length())
                    .put("text", text)
                    .put("conversation_id", conversationId)
                    .put("ts", System.currentTimeMillis()));
        } catch (Exception e) { return false; }
        prefs(c).edit().putString("pending", queue.toString()).apply();
        return true;
    }

    static void removePending(Context c, String id) {
        JSONArray queue = pending(c);
        JSONArray kept = new JSONArray();
        for (int i = 0; i < queue.length(); i++) {
            JSONObject item = queue.optJSONObject(i);
            if (item != null && !id.equals(item.optString("id"))) kept.put(item);
        }
        prefs(c).edit().putString("pending", kept.toString()).apply();
    }
}
