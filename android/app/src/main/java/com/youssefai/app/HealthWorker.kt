package com.youssefai.app

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * Checks the backend every 15 minutes (the shortest interval WorkManager allows)
 * and tells the owner when it stops answering, because the app is useless
 * without it running in Termux.
 */
class HealthWorker(appContext: Context, params: WorkerParameters) :
    CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        val url = Prefs.baseUrl(applicationContext) ?: return Result.success()
        val probe = withContext(Dispatchers.IO) { ServerProbe.check(url) }
        val healthy = probe is ProbeResult.Ok
        val previous = Prefs.lastHealthy(applicationContext)
        if (previous != null && previous != healthy) {
            notify(healthy, url)
        }
        Prefs.setLastHealthy(applicationContext, healthy)
        return Result.success()
    }

    private fun notify(healthy: Boolean, url: String) {
        val context = applicationContext
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (manager.getNotificationChannel(CHANNEL_ID) == null) {
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, context.getString(R.string.notif_channel), NotificationManager.IMPORTANCE_DEFAULT)
            )
        }
        val open = PendingIntent.getActivity(
            context,
            0,
            Intent(context, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val title = context.getString(if (healthy) R.string.notif_up_title else R.string.notif_down_title)
        val body = context.getString(if (healthy) R.string.notif_up_body else R.string.notif_down_body, url)
        val notification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        manager.notify(NOTIFICATION_ID, notification)
    }

    companion object {
        const val CHANNEL_ID = "server_health"
        const val NOTIFICATION_ID = 4201
        const val UNIQUE_NAME = "youssef_ai_health"
    }
}
