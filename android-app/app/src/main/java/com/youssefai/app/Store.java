package com.youssefai.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Pairing state. The device token is encrypted with an AndroidKeyStore key. */
final class Store {
    private static final String PREFS = "youssefai";
    private static final String KEY_ALIAS = "youssef-companion-token";

    private Store() {}

    // Decrypted/validated values are read on almost every request and
    // screen; loading AndroidKeyStore + decrypting each time is wasted
    // work on a mid-range phone. Cache in process memory only, and
    // invalidate on every write below. Nothing new is stored on disk.
    private static volatile String cachedServer;
    private static volatile String cachedSession;
    private static volatile String cachedToken;
    private static volatile String cachedName;
    private static volatile Integer cachedAge;

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    /**
     * Effective endpoint: the user's saved HTTPS endpoint wins, then the
     * production endpoint injected at build time (XAI_SERVER_URL ->
     * BuildConfig). An upgraded install therefore keeps reaching the
     * server it already paired/logged in with, even when a later build
     * injects a different default; a fresh install uses the injected
     * default; with neither, the user enters one in the app.
     */
    static String server(Context c) {
        String hit = cachedServer;
        if (hit != null) return hit;
        String saved = savedServer(c);
        String value = Api.isValidServer(saved)
                ? Api.validateServer(saved) : injectedServer();
        cachedServer = value;
        return value;
    }
    static String savedServer(Context c) {
        return prefs(c).getString("server", "");
    }
    static String injectedServer() {
        String injected = BuildConfig.DEFAULT_SERVER_URL;
        return Api.isValidServer(injected) ? Api.validateServer(injected) : "";
    }
    /** Save a user-chosen endpoint; only validated HTTPS is stored. */
    static void setServer(Context c, String v) {
        cachedServer = Api.validateServer(v);
        prefs(c).edit().putString("server", cachedServer).commit();
    }
    /** Forget the custom endpoint and fall back to the build default. */
    static void clearServer(Context c) {
        cachedServer = null;
        prefs(c).edit().remove("server").commit();
    }
    static boolean stopped(Context c) { return prefs(c).getBoolean("stopped", false); }
    static void setStopped(Context c, boolean v) {
        // commit(), not apply(): the kill switch must survive the
        // process dying in the same instant the user taps stop.
        prefs(c).edit().putBoolean("stopped", v)
                .putLong("stopped_at", v ? System.currentTimeMillis() : 0L)
                .commit();
    }
    static long stoppedAt(Context c) { return prefs(c).getLong("stopped_at", 0L); }
    static boolean wakeWordEnabled(Context c) {
        return prefs(c).getBoolean("wake_word_enabled", false);
    }
    static void setWakeWordEnabled(Context c, boolean v) {
        // commit(): the wake service reads this from another thread
        // and must never see a stale enabled flag after the user
        // turned it off (or the reverse).
        prefs(c).edit().putBoolean("wake_word_enabled", v).commit();
    }
    static boolean paired(Context c) { return !token(c).isEmpty(); }

    static void saveToken(Context c, String token) {
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, key());
            String iv = Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP);
            String body = Base64.encodeToString(
                    cipher.doFinal(token.getBytes(StandardCharsets.UTF_8)), Base64.NO_WRAP);
            cachedToken = token;
            prefs(c).edit().putString("token", iv + ":" + body).commit();
        } catch (Exception e) {
            // Never fall back to plaintext for a credential.
            throw new IllegalStateException("تعذر حفظ توكن الجهاز بأمان", e);
        }
    }

    static String token(Context c) {
        String hit = cachedToken;
        if (hit != null) return hit;
        String saved = prefs(c).getString("token", "");
        if (saved.isEmpty() || !saved.contains(":")) return "";
        try {
            String[] parts = saved.split(":", 2);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key(),
                    new GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)));
            cachedToken = new String(cipher.doFinal(
                    Base64.decode(parts[1], Base64.NO_WRAP)),
                    StandardCharsets.UTF_8);
            return cachedToken;
        } catch (Exception e) {
            cachedToken = "";
            return "";
        }
    }

    // Chat session (guest account) + profile, token encrypted like the device token.
    static void saveProfile(Context c, String name, int age) {
        cachedName = name == null ? "" : name;
        cachedAge = age;
        prefs(c).edit().putString("name", cachedName)
                .putInt("age", age).apply();
    }
    static String name(Context c) {
        String hit = cachedName;
        if (hit == null) {
            hit = prefs(c).getString("name", "");
            cachedName = hit;
        }
        return hit;
    }
    static int age(Context c) {
        Integer hit = cachedAge;
        if (hit == null) {
            hit = prefs(c).getInt("age", 0);
            cachedAge = hit;
        }
        return hit;
    }
    static void saveSession(Context c, String token) {
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, key());
            String iv = Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP);
            String body = Base64.encodeToString(
                    cipher.doFinal(token.getBytes(StandardCharsets.UTF_8)), Base64.NO_WRAP);
            cachedSession = token;
            prefs(c).edit().putString("session", iv + ":" + body).commit();
        } catch (Exception e) {
            throw new IllegalStateException("تعذر حفظ الجلسة بأمان", e);
        }
    }
    static String session(Context c) {
        String hit = cachedSession;
        if (hit != null) return hit;
        String saved = prefs(c).getString("session", "");
        if (!saved.contains(":")) return "";
        try {
            String[] parts = saved.split(":", 2);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key(),
                    new GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)));
            cachedSession = new String(cipher.doFinal(
                    Base64.decode(parts[1], Base64.NO_WRAP)),
                    StandardCharsets.UTF_8);
            return cachedSession;
        } catch (Exception e) { cachedSession = ""; return ""; }
    }
    static void clearSession(Context c) {
        cachedSession = "";
        cachedName = "";
        cachedAge = 0;
        prefs(c).edit().remove("session").remove("name").remove("age")
                .remove("email").remove("is_owner").remove("role")
                .remove("conversation_id").remove("draft").commit();
    }
    static void saveAccount(Context c, String email, boolean isOwner) {
        prefs(c).edit().putString("email", email == null ? "" : email)
                .putBoolean("is_owner", isOwner).apply();
    }
    static String email(Context c) { return prefs(c).getString("email", ""); }
    static boolean isOwner(Context c) { return prefs(c).getBoolean("is_owner", false); }
    // Effective role from the server (owner|admin|user); UI hint only —
    // the server re-checks every /api/admin call.
    static void saveRole(Context c, String role) {
        prefs(c).edit().putString("role", role == null ? "user" : role).apply();
    }
    static String role(Context c) { return prefs(c).getString("role", "user"); }
    static boolean isAdminOrOwner(Context c) {
        return isOwner(c) || "admin".equals(role(c)) || "owner".equals(role(c));
    }
    // Unsent composer draft, kept across rotation/process death.
    static void saveDraft(Context c, String v) {
        prefs(c).edit().putString("draft", v == null ? "" : v).apply();
    }
    static String draft(Context c) { return prefs(c).getString("draft", ""); }

    static long conversationId(Context c) { return prefs(c).getLong("conversation_id", 0); }
    static void setConversationId(Context c, long id) {
        prefs(c).edit().putLong("conversation_id", id).apply();
    }

    static void unpair(Context c) {
        cachedToken = "";
        prefs(c).edit().remove("token").putBoolean("stopped", true)
                .putLong("stopped_at", System.currentTimeMillis()).commit();
        log(c, "تم إلغاء الإقران من التليفون");
    }

    // Synchronized: two threads racing first use must not generate
    // two keys and orphan the first encrypted credential.
    private static synchronized SecretKey key() throws Exception {
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        if (!ks.containsAlias(KEY_ALIAS)) {
            KeyGenerator gen = KeyGenerator.getInstance(
                    KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
            gen.init(new KeyGenParameterSpec.Builder(KEY_ALIAS,
                    KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .build());
            gen.generateKey();
        }
        return (SecretKey) ks.getKey(KEY_ALIAS, null);
    }

    // Unsent attachment (content URI + metadata), so rotation or the
    // process being killed on a low-memory phone does not lose the
    // file the user already picked. The URI grant is persistable.
    static void saveAttachmentDraft(Context c, String uri, String name,
                                    String type, long size) {
        prefs(c).edit().putString("attachment_uri", uri == null ? "" : uri)
                .putString("attachment_name", name == null ? "" : name)
                .putString("attachment_type", type == null ? "" : type)
                .putLong("attachment_size", size).commit();
    }
    static String attachmentUri(Context c) {
        return prefs(c).getString("attachment_uri", "");
    }
    static String attachmentName(Context c) {
        return prefs(c).getString("attachment_name", "");
    }
    static String attachmentType(Context c) {
        return prefs(c).getString("attachment_type", "");
    }
    static long attachmentSize(Context c) {
        return prefs(c).getLong("attachment_size", 0L);
    }
    static void clearAttachmentDraft(Context c) {
        prefs(c).edit().remove("attachment_uri")
                .remove("attachment_name").remove("attachment_type")
                .remove("attachment_size").commit();
    }

    // Executed phone-control command ids, persisted (bounded) so a
    // command whose ack was lost is never executed twice after the
    // accessibility service or process restarts.
    static synchronized boolean markCommandSeen(Context c, String id) {
        if (id == null || id.isEmpty()) return true;
        String raw = prefs(c).getString("seen_commands", "");
        String[] parts = raw.isEmpty() ? new String[0] : raw.split("\n");
        for (String part : parts) if (id.equals(part)) return true;
        StringBuilder next = new StringBuilder(id);
        int kept = 1;
        for (String part : parts) {
            if (kept >= 200 || part.isEmpty()) break;
            next.append('\n').append(part);
            kept++;
        }
        prefs(c).edit().putString("seen_commands", next.toString()).commit();
        return false;
    }

    static synchronized void log(Context c, String event) {
        String stamp = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date());
        String old = prefs(c).getString("log", "");
        String next = stamp + "  " + event + "\n" + old;
        if (next.length() > 6000) next = next.substring(0, 6000);
        prefs(c).edit().putString("log", next).apply();
    }

    static String logText(Context c) { return prefs(c).getString("log", "لسه مفيش إجراءات."); }
}
