package com.youssefai.app

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast

/** Where the backend address is typed, tested and saved. */
class SetupActivity : Activity() {

    private lateinit var editUrl: EditText
    private lateinit var result: TextView
    private lateinit var testButton: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_setup)

        editUrl = findViewById(R.id.edit_url)
        result = findViewById(R.id.test_result)
        testButton = findViewById(R.id.btn_test)

        editUrl.setText(Prefs.baseUrl(this) ?: "http://127.0.0.1:8000")

        testButton.setOnClickListener { runTest() }
        findViewById<Button>(R.id.btn_save).setOnClickListener { save() }
        findViewById<Button>(R.id.btn_copy).setOnClickListener { copyTermuxCommand() }
    }

    private fun runTest() {
        val url = ServerProbe.normalize(editUrl.text.toString())
        if (url.isEmpty()) {
            result.setTextColor(getColor(R.color.red))
            result.text = getString(R.string.server_address) + ": ?"
            return
        }
        editUrl.setText(url)
        testButton.isEnabled = false
        result.setTextColor(getColor(R.color.muted))
        result.text = "…"

        Thread {
            val probe = ServerProbe.check(url)
            runOnUiThread {
                if (isFinishing) return@runOnUiThread
                testButton.isEnabled = true
                result.text = describe(probe)
                result.setTextColor(
                    when (probe) {
                        is ProbeResult.Ok -> getColor(R.color.green)
                        else -> getColor(R.color.red)
                    }
                )
            }
        }.start()
    }

    private fun describe(probe: ProbeResult): String = when (probe) {
        is ProbeResult.Ok ->
            "تمام ✅\napp: ${probe.app}\nstatus: ${probe.status}\nprovider: ${probe.provider}"
        is ProbeResult.HttpError ->
            "السيرفر رد بـ ${probe.code}\n${probe.body}"
        is ProbeResult.Failed ->
            "مش قادر أوصل: ${probe.message}\n\nاتأكد إن السيرفر شغال وإن العنوان صح."
    }

    private fun save() {
        val url = ServerProbe.normalize(editUrl.text.toString())
        if (url.isEmpty()) {
            Toast.makeText(this, R.string.server_address, Toast.LENGTH_SHORT).show()
            return
        }
        Prefs.setBaseUrl(this, url)
        Toast.makeText(this, url, Toast.LENGTH_SHORT).show()
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }

    private fun copyTermuxCommand() {
        val command = """
            pkg install -y git python
            git clone https://github.com/ye348164-svg/youssef-ai
            cd youssef-ai
            pip install -r requirements.txt
            python run.py
        """.trimIndent()
        val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        clipboard.setPrimaryClip(ClipData.newPlainText("YOUSSEF AI", command))
        Toast.makeText(this, R.string.copy_hint, Toast.LENGTH_SHORT).show()
    }
}
