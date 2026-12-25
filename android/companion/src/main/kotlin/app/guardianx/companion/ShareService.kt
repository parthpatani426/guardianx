package app.guardianx.companion

import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.projection.MediaProjection
import android.os.Build
import android.os.IBinder
import androidx.core.app.ServiceCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import app.guardianx.core.GuardianApi
import app.guardianx.core.LiveSession
import app.guardianx.core.MediaTypes
import app.guardianx.core.SessionStore
import app.guardianx.core.cameraCapturer
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.webrtc.ScreenCapturerAndroid
import org.webrtc.VideoCapturer
import org.webrtc.VideoTrack

/**
 * Captures screen / camera / microphone for exactly one approved session.
 *
 * It is started only after the user taps "Start sharing" and, for the screen, after
 * the system MediaProjection consent dialog. Android shows a permanent
 * foreground-service notification for as long as this service runs, and the
 * notification carries a Stop action. Nothing is recorded to disk.
 */
class ShareService : Service(), LifecycleOwner {

    private val lifecycleRegistry = LifecycleRegistry(this)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override val lifecycle: Lifecycle get() = lifecycleRegistry

    private var session: LiveSession? = null
    private var sessionId: String = ""
    private var type: String = MediaTypes.SCREEN
    private var api: GuardianApi? = null

    @Volatile
    private var closing = false

    override fun onCreate() {
        super.onCreate()
        lifecycleRegistry.currentState = Lifecycle.State.RESUMED
        Notifications.ensureChannels(this)
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            val current = session
            if (current != null) {
                current.stop()
            } else {
                stopByUser()
            }
            return START_NOT_STICKY
        }
        if (session != null) return START_NOT_STICKY

        val startIntent = intent ?: run {
            stopSelf()
            return START_NOT_STICKY
        }
        sessionId = startIntent.getStringExtra(EXTRA_SESSION_ID).orEmpty()
        type = startIntent.getStringExtra(EXTRA_TYPE) ?: MediaTypes.SCREEN
        if (sessionId.isEmpty()) {
            stopSelf()
            return START_NOT_STICKY
        }

        val typeFlags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) foregroundType(type) else 0
        ServiceCompat.startForeground(
            this,
            Notifications.ID_SHARING,
            Notifications.sharing(this, type, sessionId),
            typeFlags,
        )
        begin(startIntent)
        return START_NOT_STICKY
    }

    private fun begin(intent: Intent) {
        val store = SessionStore(this)
        val token = store.deviceToken
        if (token == null) {
            finishSharing()
            return
        }
        CompanionState.stopped.remove(sessionId)
        CompanionState.sharing.value = sessionId
        CompanionState.status.value = "Starting ${MediaTypes.label(type)}…"

        val capturerFactory: (() -> VideoCapturer)? = when (type) {
            MediaTypes.SCREEN, MediaTypes.SCREEN_MIC -> {
                val data = projectionData(intent)
                if (data == null) {
                    CompanionState.lastError.value = "Screen permission was not granted"
                    finishSharing()
                    return
                }
                {
                    ScreenCapturerAndroid(
                        data,
                        object : MediaProjection.Callback() {
                            override fun onStop() {
                                // The user revoked capture from the system UI.
                                finishSharing()
                            }
                        },
                    )
                }
            }

            MediaTypes.CAMERA_FRONT, MediaTypes.CAMERA_FRONT_MIC ->
                ({ cameraCapturer(this, this, front = true) })

            MediaTypes.CAMERA_REAR, MediaTypes.CAMERA_REAR_MIC ->
                ({ cameraCapturer(this, this, front = false) })

            else -> null
        }

        val api = GuardianApi(store.baseUrl)
        this.api = api
        val live = LiveSession(
            context = this,
            http = api.client,
            baseUrl = store.baseUrl,
            token = token,
            sessionId = sessionId,
            role = LiveSession.Role.SHARER,
            audioOnly = type == MediaTypes.MICROPHONE,
            withAudio = MediaTypes.hasAudio(type),
            screencast = MediaTypes.isScreen(type),
            videoCapturerFactory = capturerFactory,
            listener = object : LiveSession.Listener {
                override fun onState(state: String, label: String) {
                    CompanionState.status.value = label
                    if (state != "ended") Notifications.updateSharing(this@ShareService, label)
                }

                override fun onRemoteVideo(track: VideoTrack) = Unit

                override fun onEnded() {
                    finishSharing()
                }

                override fun onError(error: Throwable) {
                    CompanionState.lastError.value = error.message ?: "The session failed"
                }
            },
        )
        session = live
        live.start()
    }

    /** Local stop: end the session on the server too, so the parent cannot keep retrying. */
    private fun stopByUser() {
        if (sessionId.isNotEmpty()) CompanionState.stopped.add(sessionId)
        CompanionState.sharing.value = null
        Notifications.cancel(this, Notifications.ID_SHARING)
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        notifyServerStop()
        stopSelf()
    }

    private fun finishSharing() {
        if (closing) return
        closing = true
        val current = session
        session = null
        runCatching { current?.finish("Sharing stopped") }
        if (sessionId.isNotEmpty()) CompanionState.stopped.add(sessionId)
        CompanionState.sharing.value = null
        CompanionState.status.value = "Linked and standing by"
        Notifications.cancel(this, Notifications.ID_SHARING)
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        notifyServerStop()
        scope.cancel()
        stopSelf()
    }

    /**
     * Closes the session row even if this service is being torn down: otherwise the
     * parent would keep seeing an "ACTIVE" session that nobody is streaming.
     */
    private fun notifyServerStop() {
        if (sessionId.isEmpty()) return
        val store = SessionStore(this)
        val token = store.deviceToken ?: return
        val id = sessionId
        val client = api ?: GuardianApi(store.baseUrl)
        val root = store.baseUrl
        Thread({
            kotlinx.coroutines.runBlocking {
                runCatching { client.stopSession(token, id) }
                    .recoverCatching { GuardianApi(root).stopSession(token, id) }
            }
        }, "gx-stop").apply {
            isDaemon = false
            start()
        }
    }

    override fun onDestroy() {
        val current = session
        session = null
        runCatching { current?.finish("Sharing stopped") }
        CompanionState.sharing.value = null
        if (!closing) notifyServerStop()
        closing = true
        lifecycleRegistry.currentState = Lifecycle.State.DESTROYED
        scope.cancel()
        super.onDestroy()
    }

    @Suppress("DEPRECATION")
    private fun projectionData(intent: Intent): Intent? =
        if (Build.VERSION.SDK_INT >= 33) {
            intent.getParcelableExtra(EXTRA_PROJECTION, Intent::class.java)
        } else {
            intent.getParcelableExtra(EXTRA_PROJECTION)
        }

    /**
     * Every type this capture uses, ORed together: Android rejects a foreground service
     * that touches the camera, the microphone or the screen without the matching type.
     */
    private fun foregroundType(type: String): Int {
        var flags = 0
        if (MediaTypes.isScreen(type)) {
            flags = flags or android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
        }
        if (MediaTypes.isCamera(type)) {
            flags = flags or android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
        }
        if (MediaTypes.hasAudio(type)) {
            flags = flags or android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        }
        return flags
    }

    companion object {
        const val ACTION_STOP = "app.guardianx.companion.SHARE_STOP"
        const val EXTRA_SESSION_ID = "session_id"
        const val EXTRA_TYPE = "type"
        const val EXTRA_PROJECTION = "projection"

        fun start(context: Context, sessionId: String, type: String, projection: Intent? = null) {
            val intent = Intent(context, ShareService::class.java)
                .putExtra(EXTRA_SESSION_ID, sessionId)
                .putExtra(EXTRA_TYPE, type)
            if (projection != null) intent.putExtra(EXTRA_PROJECTION, projection)
            androidx.core.content.ContextCompat.startForegroundService(context, intent)
        }

        /**
         * Routes through the service so the session is closed on the server as well,
         * not only torn down on this phone.
         */
        fun stop(context: Context) {
            val intent = Intent(context, ShareService::class.java).setAction(ACTION_STOP)
            runCatching { context.startService(intent) }
                .onFailure { context.stopService(Intent(context, ShareService::class.java)) }
        }
    }
}
