package com.youssefai.app

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

/**
 * The only thing this app stores: the address of the backend, encrypted at rest
 * with a key held in the Android keystore (AES256-GCM master key).
 */
object Prefs {

    private const val FILE = "youssef_ai_secure"
    private const val KEY_BASE_URL = "base_url"
    private const val KEY_LAST_HEALTHY = "last_healthy"

    private var cached: SharedPreferences? = null

    @Synchronized
    private fun store(context: Context): SharedPreferences {
        cached?.let { return it }
        val app = context.applicationContext
        val masterKey = MasterKey.Builder(app)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
            .build()
        val prefs = EncryptedSharedPreferences.create(
            app,
            FILE,
            masterKey,
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
        )
        cached = prefs
        return prefs
    }

    fun baseUrl(context: Context): String? =
        try {
            store(context).getString(KEY_BASE_URL, null)
        } catch (e: Exception) {
            null
        }

    fun setBaseUrl(context: Context, url: String) {
        store(context).edit().putString(KEY_BASE_URL, url).apply()
    }

    fun lastHealthy(context: Context): Boolean? =
        try {
            if (store(context).contains(KEY_LAST_HEALTHY)) store(context).getBoolean(KEY_LAST_HEALTHY, true) else null
        } catch (e: Exception) {
            null
        }

    fun setLastHealthy(context: Context, healthy: Boolean) {
        try {
            store(context).edit().putBoolean(KEY_LAST_HEALTHY, healthy).apply()
        } catch (e: Exception) {
            // Nothing to recover: the next run simply re-notifies once.
        }
    }
}
