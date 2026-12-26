package com.youssefai.app

import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

sealed class ProbeResult {
    data class Ok(val app: String, val status: String, val provider: String) : ProbeResult()
    data class HttpError(val code: Int, val body: String) : ProbeResult()
    data class Failed(val message: String) : ProbeResult()
}

/** A plain HTTP GET from native code. No JavaScript, no WebView, no page. */
object ServerProbe {

    private const val TIMEOUT_MS = 5000

    fun normalize(raw: String): String {
        var text = raw.trim()
        if (text.isEmpty()) return text
        if (!text.startsWith("http://") && !text.startsWith("https://")) text = "http://$text"
        while (text.endsWith("/")) text = text.dropLast(1)
        return text
    }

    fun check(baseUrl: String): ProbeResult {
        val base = normalize(baseUrl)
        if (base.isEmpty()) return ProbeResult.Failed("empty address")
        return try {
            val result = get("$base/api/health")
            val code = result.first
            val body = result.second
            if (code == 200) {
                val json = try {
                    JSONObject(body)
                } catch (e: Exception) {
                    null
                }
                if (json == null) {
                    ProbeResult.HttpError(code, body.take(300))
                } else {
                    ProbeResult.Ok(
                        app = json.optString("app", ""),
                        status = json.optString("status", ""),
                        provider = json.optString("provider", "")
                    )
                }
            } else {
                ProbeResult.HttpError(code, body.take(300))
            }
        } catch (e: Exception) {
            ProbeResult.Failed(e.message ?: e.javaClass.simpleName)
        }
    }

    private fun get(url: String): Pair<Int, String> {
        val conn = (URL(url).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = TIMEOUT_MS
            readTimeout = TIMEOUT_MS
            instanceFollowRedirects = true
            setRequestProperty("Accept", "application/json")
            setRequestProperty("User-Agent", "YoussefAI-Android/0.1")
        }
        try {
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = stream?.bufferedReader()?.use { reader -> reader.readText().take(4000) } ?: ""
            return code to body
        } finally {
            conn.disconnect()
        }
    }
}
