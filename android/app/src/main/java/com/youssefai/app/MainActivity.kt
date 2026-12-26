package com.youssefai.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.View
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import java.util.concurrent.TimeUnit

/**
 * A native shell around the YOUSSEF AI web UI: it owns the server address, the
 * network, the file picker, the microphone permission and the "server is down"
 * screen. It is NOT a reimplementation of the app; the Python backend does the
 * work and this screen shows it.
 */
class MainActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var dot: View
    private lateinit var errorPanel: View
    private lateinit var errorTitle: TextView
    private lateinit var errorBody: TextView

    private var baseUrl: String = ""
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pendingPermission: PermissionRequest? = null

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val saved = Prefs.baseUrl(this)
        if (saved.isNullOrBlank()) {
            startActivity(Intent(this, SetupActivity::class.java))
            finish()
            return
        }
        baseUrl = saved

        setContentView(R.layout.activity_main)
        web = findViewById(R.id.web)
        dot = findViewById(R.id.status_dot)
        errorPanel = findViewById(R.id.error_panel)
        errorTitle = findViewById(R.id.error_title)
        errorBody = findViewById(R.id.error_body)

        findViewById<Button>(R.id.btn_reload).setOnClickListener { load() }
        findViewById<Button>(R.id.btn_settings).setOnClickListener { openSettings() }
        findViewById<Button>(R.id.btn_retry).setOnClickListener { load() }
        findViewById<Button>(R.id.btn_error_settings).setOnClickListener { openSettings() }
        findViewById<TextView>(R.id.title).text = baseUrl

        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mediaPlaybackRequiresUserGesture = false
            userAgentString = "$userAgentString YoussefAIAndroid/0.1"
        }
        web.webViewClient = client
        web.webChromeClient = chrome
        web.setBackgroundColor(getColor(R.color.bg))

        askForNotificationPermission()
        scheduleHealthCheck()
        load()
    }

    private val client = object : WebViewClient() {
        override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) {
            dot.setBackgroundColor(getColor(R.color.muted))
        }

        override fun onPageFinished(view: WebView, url: String?) {
            dot.setBackgroundColor(getColor(R.color.green))
            errorPanel.visibility = View.GONE
            view.visibility = View.VISIBLE
        }

        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val url = request.url.toString()
            if (url.startsWith(baseUrl, ignoreCase = true)) return false
            return openOutside(url)
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (!request.isForMainFrame) return
            dot.setBackgroundColor(getColor(R.color.red))
            showError(
                getString(R.string.error_server_down),
                getString(R.string.error_server_down_body, baseUrl)
            )
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: android.webkit.WebResourceResponse) {
            if (!request.isForMainFrame) return
            when (response.statusCode) {
                403 -> showError(
                    getString(R.string.error_loopback),
                    getString(R.string.error_loopback_body)
                )
                401 -> showError(
                    getString(R.string.error_pairing),
                    getString(R.string.error_pairing_body)
                )
                else -> showError(
                    getString(R.string.error_other),
                    "HTTP ${response.statusCode} — $baseUrl"
                )
            }
        }
    }

    private val chrome = object : WebChromeClient() {
        override fun onShowFileChooser(
            webView: WebView,
            callback: ValueCallback<Array<Uri>>,
            params: FileChooserParams
        ): Boolean {
            fileCallback?.onReceiveValue(null)
            fileCallback = callback
            return try {
                startActivityForResult(params.createIntent(), REQUEST_FILE)
                true
            } catch (e: Exception) {
                fileCallback = null
                false
            }
        }

        override fun onPermissionRequest(request: PermissionRequest) {
            val wantsAudio = request.resources.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)
            if (!wantsAudio) {
                request.deny()
                return
            }
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
            } else {
                pendingPermission = request
                requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), REQUEST_AUDIO)
            }
        }
    }

    private fun load() {
        errorPanel.visibility = View.GONE
        web.visibility = View.VISIBLE
        web.loadUrl(baseUrl)
    }

    private fun showError(title: String, body: String) {
        errorTitle.text = title
        errorBody.text = body
        errorPanel.visibility = View.VISIBLE
        web.visibility = View.GONE
    }

    private fun openSettings() {
        startActivity(Intent(this, SetupActivity::class.java))
        finish()
    }

    private fun openOutside(url: String): Boolean {
        return try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            true
        } catch (e: Exception) {
            Toast.makeText(this, url, Toast.LENGTH_SHORT).show()
            true
        }
    }

    private fun askForNotificationPermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQUEST_NOTIFICATIONS)
        }
    }

    private fun scheduleHealthCheck() {
        val request = PeriodicWorkRequestBuilder<HealthWorker>(15, TimeUnit.MINUTES).build()
        WorkManager.getInstance(this).enqueueUniquePeriodicWork(
            HealthWorker.UNIQUE_NAME,
            ExistingPeriodicWorkPolicy.UPDATE,
            request
        )
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == REQUEST_FILE) {
            val callback = fileCallback
            fileCallback = null
            if (callback == null) return
            val uri = if (resultCode == RESULT_OK) data?.data else null
            callback.onReceiveValue(if (uri != null) arrayOf(uri) else null)
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        if (requestCode == REQUEST_AUDIO) {
            val request = pendingPermission
            pendingPermission = null
            if (request != null) {
                if (grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
                    request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
                } else {
                    request.deny()
                }
            }
        }
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (errorPanel.visibility == View.VISIBLE) {
            finish()
        } else if (web.canGoBack()) {
            web.goBack()
        } else {
            finish()
        }
    }

    override fun onDestroy() {
        // onCreate returns early when no address is saved yet, so `web` may be
        // uninitialised: touching it blindly would crash on that path.
        if (::web.isInitialized) {
            web.destroy()
        }
        super.onDestroy()
    }

    companion object {
        private const val REQUEST_FILE = 1001
        private const val REQUEST_AUDIO = 1002
        private const val REQUEST_NOTIFICATIONS = 1003
    }
}
