package app.guardianx.companion

import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Build
import android.os.IBinder
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import app.guardianx.core.ApiException
import app.guardianx.core.GuardianApi
import app.guardianx.core.MediaTypes
import app.guardianx.core.SessionStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.TimeZone

/**
 * Keeps the device reachable while the app is closed: heartbeats, and polling for
 * live-view requests so the user is notified the moment a parent asks.
 *
 * This service never captures anything. Capture lives in [ShareService] and only
 * runs after the user has approved a specific session.
 */
class MonitoringService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var pollJob: Job? = null
    private var heartbeatJob: Job? = null
    private var lastNotificationState: String? = null
    private var lastAutoStartId: String? = null

    private var api: GuardianApi? = null
    private var apiRoot: String = ""

    /** Reuse one client so a poll every few seconds does not leak a connection pool. */
    private fun apiFor(store: SessionStore): GuardianApi {
        val root = store.baseUrl
        val current = api
        if (current != null && apiRoot == root) return current
        return GuardianApi(root).also {
            api = it
            apiRoot = root
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        Notifications.ensureChannels(this)
        val store = SessionStore(this)
        if (store.deviceToken == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        startForegroundSafely("Linked to ${store.deviceLabel ?: "your family"}")
        if (pollJob == null) startLoops()
        return START_STICKY
    }

    private fun startForegroundSafely(text: String) {
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
        } else {
            0
        }
        ServiceCompat.startForeground(this, Notifications.ID_MONITORING, Notifications.monitoring(this, text), type)
        lastNotificationState = text
    }

    private fun startLoops() {
        pollJob = scope.launch {
            while (isActive) {
                // Fast while a request is pending or a session is live, calm otherwise.
                delay(pollOnce())
            }
        }
        heartbeatJob = scope.launch {
            while (isActive) {
                heartbeatOnce()
                delay(HEARTBEAT_INTERVAL_MS)
            }
        }
    }

    private suspend fun pollOnce(): Long {
        val store = SessionStore(this)
        val token = store.deviceToken ?: return IDLE_POLL_MS
        val api = apiFor(store)
        try {
            val response = api.sessionRequests(token)
            CompanionState.sessions.value = response.sessions
            CompanionState.linked.value = true
            CompanionState.lastError.value = null

            val pending = response.sessions.firstOrNull { it.status == "WAITING_FOR_DEVICE" }
            val active = response.sessions.firstOrNull { it.status == "ACTIVE" }
            val text = when {
                active != null -> "Live session active — tap to open"
                pending != null -> "Request waiting for your approval"
                else -> "Linked and standing by"
            }
            CompanionState.status.value = text
            updateNotification(text)

            if (pending != null) {
                Notifications.request(this, pending).let { notification ->
                    getSystemService(android.app.NotificationManager::class.java)
                        ?.notify(Notifications.ID_REQUEST, notification)
                }
            } else {
                Notifications.cancel(this, Notifications.ID_REQUEST)
            }

            handleStandingAccess(active)
            return if (pending != null || active != null) HOT_POLL_MS else IDLE_POLL_MS
        } catch (error: ApiException) {
            if (error.status == 401 || error.status == 403) {
                CompanionState.linked.value = false
                CompanionState.status.value = "This link was revoked by a parent"
                store.unlinkDevice()
                stopSelf()
            } else {
                CompanionState.lastError.value = error.message
            }
        } catch (error: Throwable) {
            CompanionState.lastError.value = error.message ?: "Network unavailable"
        }
        return IDLE_POLL_MS
    }

    /**
     * Standing access means the parent's request is already approved, so this device
     * starts the visible capture itself instead of asking the user again.
     *
     * Screen capture keeps one platform requirement: Android's MediaProjection dialog is
     * raised from an Activity, so that one system confirmation still happens; the user
     * gets a notification inviting them to start rather than an app-level approval.
     */
    private fun handleStandingAccess(active: app.guardianx.core.MediaSessionDto?) {
        val sharing = CompanionState.sharing.value
        if (sharing != null && (active == null || active.id != sharing)) {
            // The parent stopped it, it expired, or standing access was revoked.
            ShareService.stop(this)
            lastAutoStartId = null
            return
        }
        if (active == null || !active.auto_approved) {
            if (sharing == null) Notifications.cancel(this, Notifications.ID_REQUEST)
            return
        }
        if (sharing == active.id || active.id in CompanionState.stopped) return
        if (active.type == MediaTypes.SCREEN) {
            CompanionState.status.value = "Screen access approved — tap to start sharing"
            getSystemService(android.app.NotificationManager::class.java)
                ?.notify(Notifications.ID_REQUEST, Notifications.ready(this, active))
            return
        }
        if (lastAutoStartId == active.id) return
        lastAutoStartId = active.id
        CompanionState.status.value = "Starting ${MediaTypes.label(active.type)} — standing access"
        ShareService.start(this, active.id, active.type)
    }

    private suspend fun heartbeatOnce() {
        val store = SessionStore(this)
        val token = store.deviceToken ?: return
        val api = apiFor(store)
        try {
            api.heartbeat(
                token = token,
                batteryPct = batteryPercent(),
                charging = isCharging(),
            )
        } catch (_: Throwable) {
            // Heartbeats are best-effort; the next poll reports connectivity problems.
        }
    }

    private fun updateNotification(text: String) {
        if (text == lastNotificationState) return
        lastNotificationState = text
        getSystemService(android.app.NotificationManager::class.java)
            ?.notify(Notifications.ID_MONITORING, Notifications.monitoring(this, text))
    }

    private fun batteryPercent(): Int? {
        val manager = getSystemService(BATTERY_SERVICE) as? BatteryManager ?: return null
        return manager.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY).takeIf { it in 0..100 }
    }

    private fun isCharging(): Boolean {
        val intent = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: return false
        val status = intent.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        return status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        private const val HOT_POLL_MS = 3_000L
        private const val IDLE_POLL_MS = 15_000L
        private const val HEARTBEAT_INTERVAL_MS = 60_000L

        fun start(context: Context) {
            ContextCompat.startForegroundService(context, Intent(context, MonitoringService::class.java))
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, MonitoringService::class.java))
        }

        val timezone: String get() = TimeZone.getDefault().id
    }
}
