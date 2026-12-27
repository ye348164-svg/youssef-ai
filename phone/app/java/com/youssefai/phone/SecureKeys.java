package com.youssefai.phone;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.KeyStore;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * A provider key, on this phone and nowhere else.
 *
 * The repository is public and the APK is a file anyone can unpack, so a key
 * cannot live in either. It lives here: an AES-GCM value in the app's private
 * preferences, encrypted with a key that never leaves the Android keystore and
 * cannot be exported, not even by this app. Losing the preferences file loses
 * the key rather than revealing it, and a backup of the phone carries ciphertext
 * that is useless on another device.
 *
 * The Python side never writes a key to disk: it is handed the values at
 * start-up and keeps them in memory for the life of the process.
 *
 * The bridge is only reachable from the page the app itself loads on loopback,
 * and it exposes exactly three operations: list the keys, set one, delete one.
 * There is no method here that returns a key to anything but the page that asked
 * for it, and no logging of a value anywhere.
 */
final class SecureKeys {

    private static final String STORE = "youssef_keys";
    private static final String KEYSTORE = "AndroidKeyStore";
    private static final String KEY_ALIAS = "youssef-provider-keys";
    private static final String PREFIX = "key.";

    private final Context context;

    SecureKeys(Context context) {
        this.context = context.getApplicationContext();
    }

    private SharedPreferences prefs() {
        return context.getSharedPreferences(STORE, Context.MODE_PRIVATE);
    }

    private SecretKey secret() throws Exception {
        KeyStore store = KeyStore.getInstance(KEYSTORE);
        store.load(null);
        if (store.containsAlias(KEY_ALIAS)) {
            return ((KeyStore.SecretKeyEntry) store.getEntry(KEY_ALIAS, null)).getSecretKey();
        }
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE);
        generator.init(new KeyGenParameterSpec.Builder(
                KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                // No user authentication requirement: the app reads the key at
                // start-up, before the user has done anything, and a prompt
                // there would be a prompt on every launch.
                .setUserAuthenticationRequired(false)
                .build());
        return generator.generateKey();
    }

    synchronized void put(String provider, String value) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, secret());
        byte[] iv = cipher.getIV();
        byte[] body = cipher.doFinal(value.getBytes(StandardCharsets.UTF_8));
        String encoded = Base64.encodeToString(iv, Base64.NO_WRAP) + ":"
                + Base64.encodeToString(body, Base64.NO_WRAP);
        prefs().edit().putString(PREFIX + provider, encoded).apply();
    }

    synchronized String get(String provider) {
        String encoded = prefs().getString(PREFIX + provider, "");
        if (encoded == null || encoded.isEmpty()) {
            return "";
        }
        int split = encoded.indexOf(':');
        if (split <= 0) {
            return "";
        }
        try {
            byte[] iv = Base64.decode(encoded.substring(0, split), Base64.NO_WRAP);
            byte[] body = Base64.decode(encoded.substring(split + 1), Base64.NO_WRAP);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, secret(), new GCMParameterSpec(128, iv));
            return new String(cipher.doFinal(body), StandardCharsets.UTF_8);
        } catch (Exception exc) {
            // A value this key cannot open is a value from another install or
            // another phone. It is dropped, not guessed at.
            prefs().edit().remove(PREFIX + provider).apply();
            return "";
        }
    }

    synchronized void remove(String provider) {
        prefs().edit().remove(PREFIX + provider).apply();
    }

    /** Every stored key, as the JSON object the page posts to the backend. */
    synchronized String all() {
        JSONObject out = new JSONObject();
        for (String name : new String[]{"openai", "anthropic", "gemini", "openai_compatible"}) {
            String value = get(name);
            if (!value.isEmpty()) {
                try {
                    out.put(name, value);
                } catch (Exception ignored) {
                    // A key we cannot put in the object is a key we do not have.
                }
            }
        }
        return out.toString();
    }
}
