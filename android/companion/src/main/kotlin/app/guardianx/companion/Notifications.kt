package app.guardianx.companion

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.core.app.NotificationCompat
import app.guardianx.core.MediaSessionDto
import app.guardianx.core.MediaTypes

/**
 * Every notification here is deliberately explicit: Android requires a visible
 * foreground-service notification whenever the camera, microphone or screen is in
 * use, and this app leans into that instead of hiding it.
 */
object Notifications {
    const val CHANNEL_LINK = "gx_link"
    const val CHANNEL_REQUESTS = "gx_requests"
    const val CHANNEL_SHARING = "gx_sharing"

    const val ID_MONITORING = 1001
    const val ID_REQUEST = 1002
    const val ID_SHARING = 1003

    fun ensureChannels(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_LINK, "Companion link", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Keeps the device reachable for family requests."
                setShowBadge(false)
            },
        )
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_REQUESTS, "Live view requests", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Alerts you when someone asks to see your screen or camera."
                setShowBadge(true)
            },
        )
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_SHARING, "Sharing", NotificationManager.IMPORTANCE_LOW).apply {
                description = "Always visible while your screen, camera or microphone is shared."
                setShowBadge(false)
            },
        )
    }

    fun monitoring(context: Context, text: String): Notification =
        NotificationCompat.Builder(context, CHANNEL_LINK)
            .setContentTitle("GuardianX Companion")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(openApp(context))
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()

    fun request(context: Context, session: MediaSessionDto): Notification {
        val label = MediaTypes.label(session.type)
        return NotificationCompat.Builder(context, CHANNEL_REQUESTS)
            .setContentTitle("$label request")
            .setContentText(session.purpose.ifBlank { "Someone in your family wants to see your $label." })
            .setStyle(
                NotificationCompat.BigTextStyle().bigText(
                    "${session.purpose.ifBlank { "A family member wants a live view." }}\n" +
                        "Open GuardianX to approve or decline. Nothing is shared until you say yes.",
                ),
            )
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(openApp(context))
            .build()
    }

    /** A standing grant covered the request, so this is a "ready", not an "ask". */
    fun ready(context: Context, session: MediaSessionDto): Notification {
        val label = MediaTypes.label(session.type)
        return NotificationCompat.Builder(context, CHANNEL_REQUESTS)
            .setContentTitle("$label access is already approved")
            .setContentText("Open GuardianX and tap Start sharing to begin.")
            .setStyle(
                NotificationCompat.BigTextStyle().bigText(
                    "You approved $label access in advance, so there is nothing to accept again.\n" +
                        "Open GuardianX and tap Start sharing. Android will still show its own " +
                        "confirmation before anything is captured.",
                ),
            )
            .setSmallIcon(android.R.drawable.presence_video_online)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true)
            .setContentIntent(openApp(context))
            .build()
    }

    fun sharing(context: Context, type: String, sessionId: String): Notification =
        sharingNotification(context, type, sessionId, "Tap Stop to end the live view immediately.")

    fun updateSharing(context: Context, text: String) {
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        val current = CompanionState.sharing.value ?: return
        val session = CompanionState.sessions.value.firstOrNull { it.id == current }
        val type = session?.type ?: MediaTypes.SCREEN
        manager.notify(ID_SHARING, sharingNotification(context, type, current, text))
    }

    private fun sharingNotification(context: Context, type: String, sessionId: String, text: String): Notification {
        val stop = PendingIntent.getService(
            context,
            42,
            Intent(context, ShareService::class.java)
                .setAction(ShareService.ACTION_STOP)
                .putExtra(ShareService.EXTRA_SESSION_ID, sessionId),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(context, CHANNEL_SHARING)
            .setContentTitle("Sharing your ${MediaTypes.label(type)}")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.presence_video_online)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Stop sharing", stop)
            .setContentIntent(openApp(context))
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    fun cancel(context: Context, id: Int) {
        context.getSystemService(NotificationManager::class.java)?.cancel(id)
    }

    private fun openApp(context: Context): PendingIntent = PendingIntent.getActivity(
        context,
        0,
        Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
}
