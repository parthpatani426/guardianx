package app.guardianx.parent

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import app.guardianx.core.GuardianApi
import app.guardianx.core.LiveSession
import app.guardianx.core.MediaTypes
import app.guardianx.core.SessionStore
import app.guardianx.core.WebRtcEngine
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.webrtc.SurfaceViewRenderer
import org.webrtc.VideoTrack

/**
 * The viewer side of a live session: answers the offer and renders the stream.
 *
 * Leaving this screen ends the session, so the other phone is never left streaming
 * to nobody. Nothing is recorded or saved.
 */
class LiveViewActivity : ComponentActivity() {

    private lateinit var store: SessionStore
    private lateinit var renderer: SurfaceViewRenderer
    private var live: LiveSession? = null
    private var sessionId: String = ""
    private var type: String = MediaTypes.SCREEN
    private var label: String = "Device"
    private var status by mutableStateOf("Connecting…")
    private var streaming by mutableStateOf(false)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        sessionId = intent.getStringExtra(EXTRA_SESSION_ID).orEmpty()
        type = intent.getStringExtra(EXTRA_TYPE) ?: MediaTypes.SCREEN
        label = intent.getStringExtra(EXTRA_LABEL) ?: "Device"
        store = SessionStore(this)

        if (sessionId.isEmpty() || store.userToken == null) {
            finish()
            return
        }

        WebRtcEngine.ensure(this)
        renderer = SurfaceViewRenderer(this).apply {
            init(WebRtcEngine.eglBase.eglBaseContext, null)
            setEnableHardwareScaler(true)
            setMirror(false)
            setScalingType(org.webrtc.RendererCommon.ScalingType.SCALE_ASPECT_FIT)
        }
        startLive()

        setContent {
            GuardianXTheme { Viewer() }
        }
    }

    @Composable
    private fun Viewer() {
        BackHandler { stopEverything() }
        Box(Modifier.fillMaxSize().background(Color.Black)) {
            AndroidView(factory = { renderer }, modifier = Modifier.fillMaxSize())
            Column(
                Modifier
                    .align(Alignment.TopCenter)
                    .fillMaxWidth()
                    .padding(16.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    "${MediaTypes.label(type)} · $label",
                    color = Color.White,
                    fontWeight = FontWeight.SemiBold,
                    style = MaterialTheme.typography.titleMedium,
                )
                Text(
                    status,
                    color = if (streaming) Color(0xFF7CE38B) else Color(0xFFF6C177),
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            Button(
                onClick = { stopEverything() },
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .padding(24.dp),
            ) {
                Text("Stop live view")
            }
        }
    }

    private fun startLive() {
        val token = store.userToken ?: return
        val api = GuardianApi(store.baseUrl)
        live = LiveSession(
            context = this,
            http = api.client,
            baseUrl = store.baseUrl,
            token = token,
            sessionId = sessionId,
            role = LiveSession.Role.VIEWER,
            listener = object : LiveSession.Listener {
                override fun onState(state: String, text: String) {
                    status = text
                    streaming = state == "connected"
                }

                override fun onRemoteVideo(track: VideoTrack) {
                    track.addSink(renderer)
                    streaming = true
                }

                override fun onEnded() {
                    streaming = false
                    status = "Session ended"
                    runCatching { renderer.clearImage() }
                }

                override fun onError(error: Throwable) {
                    status = error.message ?: "The stream could not start"
                }
            },
        ).also { it.start() }
    }

    private fun stopEverything() {
        val token = store.userToken
        if (token != null && sessionId.isNotEmpty()) {
            scope.launch { runCatching { GuardianApi(store.baseUrl).stopSession(token, sessionId) } }
        }
        live?.stop()
        live = null
        finish()
    }

    override fun onDestroy() {
        live?.finish("Viewer closed")
        live = null
        runCatching { renderer.release() }
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        const val EXTRA_SESSION_ID = "session_id"
        const val EXTRA_TYPE = "type"
        const val EXTRA_LABEL = "label"
    }
}
