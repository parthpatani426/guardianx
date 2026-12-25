package app.guardianx.core

import android.content.Context
import okhttp3.OkHttpClient
import org.webrtc.AudioSource
import org.webrtc.AudioTrack
import org.webrtc.DataChannel
import org.webrtc.DefaultVideoDecoderFactory
import org.webrtc.DefaultVideoEncoderFactory
import org.webrtc.EglBase
import org.webrtc.IceCandidate
import org.webrtc.MediaConstraints
import org.webrtc.MediaStream
import org.webrtc.PeerConnection
import org.webrtc.PeerConnectionFactory
import org.webrtc.RtpReceiver
import org.webrtc.RtpTransceiver
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.SurfaceTextureHelper
import org.webrtc.VideoCapturer
import org.webrtc.VideoSource
import org.webrtc.VideoTrack
import java.util.concurrent.Executors

/**
 * Process-wide WebRTC factory. Creating more than one factory per process is a
 * well-known source of crashes, so both apps share this single instance.
 */
object WebRtcEngine {
    @Volatile
    private var ready = false

    lateinit var eglBase: EglBase
        private set

    lateinit var factory: PeerConnectionFactory
        private set

    fun ensure(context: Context): Boolean = synchronized(this) {
        if (ready) return true
        return try {
            PeerConnectionFactory.initialize(
                PeerConnectionFactory.InitializationOptions.builder(context.applicationContext)
                    .setEnableInternalTracer(false)
                    .createInitializationOptions(),
            )
            eglBase = EglBase.create()
            factory = PeerConnectionFactory.builder()
                .setVideoEncoderFactory(DefaultVideoEncoderFactory(eglBase.eglBaseContext, true, true))
                .setVideoDecoderFactory(DefaultVideoDecoderFactory(eglBase.eglBaseContext))
                .createPeerConnectionFactory()
            ready = true
            true
        } catch (error: Throwable) {
            android.util.Log.e("GuardianX", "WebRTC initialisation failed", error)
            false
        }
    }
}

/**
 * One live media session, from either side of the call.
 *
 * Sharer (Companion): captures after an explicit user action, offers, then streams.
 * Viewer (parent): answers and renders the remote track.
 *
 * Nothing is recorded. Stopping, ending or losing the channel tears the peer
 * connection and the capture down immediately.
 */
class LiveSession(
    private val context: Context,
    private val http: OkHttpClient,
    private val baseUrl: String,
    private val token: String,
    private val sessionId: String,
    private val role: Role,
    private val audioOnly: Boolean = false,
    /** Send this phone's microphone together with the picture (the `_mic` types). */
    private val withAudio: Boolean = false,
    private val screencast: Boolean = false,
    private val captureWidth: Int = 1280,
    private val captureHeight: Int = 720,
    private val captureFps: Int = 20,
    private val videoCapturerFactory: (() -> VideoCapturer)? = null,
    private val listener: Listener,
) {
    enum class Role { SHARER, VIEWER }

    interface Listener {
        fun onState(state: String, label: String)
        fun onRemoteVideo(track: VideoTrack)
        fun onEnded()
        fun onError(error: Throwable)
    }

    private val executor = Executors.newSingleThreadExecutor { runnable -> Thread(runnable, "gx-signalling") }

    @Volatile
    private var finished = false

    private var channel: SignalChannel? = null
    private var peerConnection: PeerConnection? = null
    private var surfaceTextureHelper: SurfaceTextureHelper? = null
    private var videoSource: VideoSource? = null
    private var videoTrack: VideoTrack? = null
    private var audioSource: AudioSource? = null
    private var audioTrack: AudioTrack? = null
    private var videoCapturer: VideoCapturer? = null
    private val pendingIce = mutableListOf<IceCandidate>()
    private var hasRemoteDescription = false
    private var lastServers: List<PeerConnection.IceServer> = emptyList()

    /** A viewer is in the signalling room. Only then is an offer worth sending. */
    private var viewerPresent = false
    private var offered = false

    fun start() {
        WebRtcEngine.ensure(context)
        listener.onState("connecting", "Opening the live channel…")
        channel = SignalChannel(
            url = GuardianApi.signalUrl(baseUrl, sessionId, token),
            client = http,
            onMessage = ::onSignal,
            onClosed = { _, _ -> finish("The live channel closed") },
        ).also { it.connect() }
    }

    /** User pressed stop: tell the other peer, then tear everything down. */
    fun stop() {
        if (finished) return
        channel?.send(SignalMessage(kind = "bye"))
        finish("Session ended")
    }

    fun finish(reason: String) {
        if (finished) return
        finished = true
        runCatching { videoCapturer?.stopCapture() }
        runCatching { videoCapturer?.dispose() }
        videoCapturer = null
        runCatching { videoTrack?.dispose() }
        videoTrack = null
        runCatching { videoSource?.dispose() }
        videoSource = null
        runCatching { audioTrack?.dispose() }
        audioTrack = null
        runCatching { audioSource?.dispose() }
        audioSource = null
        runCatching { surfaceTextureHelper?.dispose() }
        surfaceTextureHelper = null
        runCatching { peerConnection?.close() }
        runCatching { peerConnection?.dispose() }
        peerConnection = null
        channel?.close()
        channel = null
        executor.shutdown()
        listener.onState("ended", reason)
        listener.onEnded()
    }

    // ---------------------------------------------------------------- signalling

    private fun onSignal(message: SignalMessage) {
        if (message.type == "joined") {
            val servers = message.ice_servers.mapNotNull { runCatching { it.toIceServer() }.getOrNull() }
            runOnSignalThread { buildPeer(servers) }
            return
        }
        if (message.type == "peer_joined") {
            val arrived = message.role
            runOnSignalThread { onPeerJoined(arrived) }
            return
        }
        if (message.kind == null) return
        runOnSignalThread {
            when (message.kind) {
                "offer" -> if (role == Role.VIEWER) applyRemoteOffer(message.sdp)
                "answer" -> if (role == Role.SHARER) applyRemoteAnswer(message.sdp)
                "ice" -> message.candidate?.let { candidate ->
                    addRemoteCandidate(IceCandidate(candidate.sdpMid, candidate.sdpMLineIndex ?: 0, candidate.candidate))
                }
                "bye" -> finish("The other side ended the session")
            }
        }
    }

    private fun runOnSignalThread(block: () -> Unit) {
        runCatching { executor.execute { runCatching(block).onFailure { reportError(it) } } }
    }

    private fun buildPeer(servers: List<PeerConnection.IceServer>) {
        lastServers = servers
        openPeer()
        if (role == Role.SHARER) {
            startCapture()
            maybeOffer()
        } else {
            listener.onState("waiting", "Waiting for the device to start sending…")
        }
    }

    /**
     * The other peer entered (or re-entered) the room.
     *
     * The shaper offers only once someone can answer: an offer sent to an empty room
     * is relayed to nobody and the session would sit there for ever. A viewer may also
     * rejoin after the app was backgrounded, so the connection is rebuilt and the
     * offer is sent again.
     */
    private fun onPeerJoined(arrived: String?) {
        if (role == Role.SHARER) {
            if (arrived != null && arrived != "viewer") return
            viewerPresent = true
            if (peerConnection != null || lastServers.isNotEmpty()) {
                openPeer()
                maybeOffer()
            }
        } else {
            listener.onState("waiting", "The device is connected — waiting for its stream…")
        }
    }

    /** (Re)creates the peer connection and re-attaches any local track to it. */
    private fun openPeer() {
        runCatching { peerConnection?.close() }
        runCatching { peerConnection?.dispose() }
        hasRemoteDescription = false
        offered = false
        pendingIce.clear()
        val config = PeerConnection.RTCConfiguration(lastServers).apply {
            sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            bundlePolicy = PeerConnection.BundlePolicy.MAXBUNDLE
            iceTransportsType = PeerConnection.IceTransportsType.ALL
            enableCpuOveruseDetection = true
        }
        val pc = WebRtcEngine.factory.createPeerConnection(config, observer)
        peerConnection = pc
        videoTrack?.let { track -> pc?.addTrack(track, listOf("gx-stream")) }
        audioTrack?.let { track -> pc?.addTrack(track, listOf("gx-stream")) }
    }

    private fun maybeOffer() {
        if (role != Role.SHARER || offered) return
        if (peerConnection == null) return
        if (!viewerPresent) {
            val what = when {
                audioOnly -> "audio"
                screencast && withAudio -> "the screen and the microphone"
                screencast -> "the screen"
                withAudio -> "the camera and the microphone"
                else -> "the camera"
            }
            listener.onState(
                "capturing",
                "Ready to share $what — waiting for a family member to open the live view…",
            )
            return
        }
        offered = true
        createOffer()
    }

    private fun startCapture() {
        val pc = peerConnection ?: return
        // openPeer() runs again when a viewer rejoins; the capture is kept alive.
        if (audioSource != null || videoSource != null) return
        if (audioOnly || withAudio) {
            val source = WebRtcEngine.factory.createAudioSource(MediaConstraints())
            audioSource = source
            val track = WebRtcEngine.factory.createAudioTrack("gx-audio0", source)
            audioTrack = track
            pc.addTrack(track, listOf("gx-stream"))
        }
        if (audioOnly) {
            listener.onState("capturing", "Sending audio from this device…")
            return
        }
        val capturer = videoCapturerFactory?.invoke()
            ?: throw IllegalStateException("No capture source was provided")
        videoCapturer = capturer
        val helper = SurfaceTextureHelper.create("gx-capture", WebRtcEngine.eglBase.eglBaseContext)
        surfaceTextureHelper = helper
        val source = WebRtcEngine.factory.createVideoSource(screencast)
        videoSource = source
        capturer.initialize(helper, context, source.capturerObserver)
        capturer.startCapture(captureWidth, captureHeight, captureFps)
        val track = WebRtcEngine.factory.createVideoTrack("gx-video0", source)
        videoTrack = track
        pc.addTrack(track, listOf("gx-stream"))
        val what = when {
            screencast && withAudio -> "the screen and the microphone"
            screencast -> "the screen"
            withAudio -> "the camera and the microphone"
            else -> "the camera"
        }
        listener.onState("capturing", "Sending $what from this device…")
    }

    private fun createOffer() {
        peerConnection?.createOffer(
            object : SdpObserver {
                override fun onCreateSuccess(description: SessionDescription?) {
                    description?.let { applyLocal(it) }
                }

                override fun onSetSuccess() = Unit
                override fun onCreateFailure(error: String?) = reportError(IllegalStateException(error))
                override fun onSetFailure(error: String?) = reportError(IllegalStateException(error))
            },
            MediaConstraints(),
        )
    }

    private fun applyLocal(description: SessionDescription) {
        peerConnection?.setLocalDescription(
            object : SdpObserver {
                override fun onCreateSuccess(description: SessionDescription?) = Unit
                override fun onSetSuccess() {
                    val type = description.type.canonicalForm()
                    channel?.send(SignalMessage(kind = type, type = type, sdp = description.description))
                    if (description.type == SessionDescription.Type.OFFER) {
                        listener.onState("negotiating", "Waiting for the viewer to accept…")
                    }
                }

                override fun onCreateFailure(error: String?) = reportError(IllegalStateException(error))
                override fun onSetFailure(error: String?) = reportError(IllegalStateException(error))
            },
            description,
        )
    }

    private fun applyRemoteOffer(sdp: String?) {
        val pc = peerConnection ?: return
        if (sdp.isNullOrBlank()) return
        pc.setRemoteDescription(
            object : SdpObserver {
                override fun onCreateSuccess(description: SessionDescription?) = Unit
                override fun onSetSuccess() {
                    hasRemoteDescription = true
                    flushIce()
                    pc.createAnswer(
                        object : SdpObserver {
                            override fun onCreateSuccess(description: SessionDescription?) {
                                description?.let { applyLocal(it) }
                            }

                            override fun onSetSuccess() = Unit
                            override fun onCreateFailure(error: String?) = reportError(IllegalStateException(error))
                            override fun onSetFailure(error: String?) = reportError(IllegalStateException(error))
                        },
                        MediaConstraints(),
                    )
                    listener.onState("connecting", "Joining the stream…")
                }

                override fun onCreateFailure(error: String?) = reportError(IllegalStateException(error))
                override fun onSetFailure(error: String?) = reportError(IllegalStateException(error))
            },
            SessionDescription(SessionDescription.Type.OFFER, sdp),
        )
    }

    private fun applyRemoteAnswer(sdp: String?) {
        val pc = peerConnection ?: return
        if (sdp.isNullOrBlank()) return
        pc.setRemoteDescription(
            object : SdpObserver {
                override fun onCreateSuccess(description: SessionDescription?) = Unit
                override fun onSetSuccess() {
                    hasRemoteDescription = true
                    flushIce()
                    listener.onState("connecting", "Establishing the direct connection…")
                }

                override fun onCreateFailure(error: String?) = reportError(IllegalStateException(error))
                override fun onSetFailure(error: String?) = reportError(IllegalStateException(error))
            },
            SessionDescription(SessionDescription.Type.ANSWER, sdp),
        )
    }

    private fun addRemoteCandidate(candidate: IceCandidate) {
        if (!hasRemoteDescription) {
            pendingIce.add(candidate)
            return
        }
        runCatching { peerConnection?.addIceCandidate(candidate) }
    }

    private fun flushIce() {
        val queued = pendingIce.toList()
        pendingIce.clear()
        queued.forEach { runCatching { peerConnection?.addIceCandidate(it) } }
    }

    private fun reportError(error: Throwable) {
        listener.onError(error)
    }

    // ---------------------------------------------------------------- peer observer

    private val observer = object : PeerConnection.Observer {
        override fun onSignalingChange(state: PeerConnection.SignalingState?) = Unit
        override fun onIceConnectionChange(state: PeerConnection.IceConnectionState?) = Unit
        override fun onIceConnectionReceivingChange(receiving: Boolean) = Unit
        override fun onIceGatheringChange(state: PeerConnection.IceGatheringState?) = Unit
        override fun onIceCandidatesRemoved(candidates: Array<out IceCandidate>?) = Unit
        override fun onAddStream(stream: MediaStream?) = Unit
        override fun onRemoveStream(stream: MediaStream?) = Unit
        override fun onDataChannel(channel: DataChannel?) = Unit
        override fun onRenegotiationNeeded() = Unit
        override fun onAddTrack(receiver: RtpReceiver?, streams: Array<out MediaStream>?) = Unit

        override fun onIceCandidate(candidate: IceCandidate?) {
            if (candidate == null) return
            channel?.send(
                SignalMessage(
                    kind = "ice",
                    candidate = IceCandidateDto(candidate.sdp, candidate.sdpMid, candidate.sdpMLineIndex),
                ),
            )
        }

        override fun onTrack(transceiver: RtpTransceiver?) {
            val track = transceiver?.receiver?.track() ?: return
            when (track) {
                is VideoTrack -> {
                    listener.onRemoteVideo(track)
                    listener.onState("connected", "Live")
                }
                // Remote audio plays through the device's own audio module.
                is AudioTrack -> track.setEnabled(true)
            }
        }

        override fun onConnectionChange(newState: PeerConnection.PeerConnectionState?) {
            when (newState) {
                PeerConnection.PeerConnectionState.CONNECTED ->
                    listener.onState("connected", if (role == Role.VIEWER) "Live" else "Live on this device")

                PeerConnection.PeerConnectionState.CONNECTING ->
                    listener.onState("connecting", "Establishing the direct connection…")

                PeerConnection.PeerConnectionState.DISCONNECTED ->
                    listener.onState("disconnected", "Connection interrupted — trying to recover…")

                PeerConnection.PeerConnectionState.FAILED -> {
                    listener.onState("failed", "Connection failed. A TURN relay is needed on this network.")
                    listener.onError(IllegalStateException("ICE negotiation failed"))
                }

                else -> Unit
            }
        }
    }
}

/** Convenience factory so the companion can build a camera capturer without WebRTC types in its UI. */
fun cameraCapturer(
    context: Context,
    lifecycleOwner: androidx.lifecycle.LifecycleOwner,
    front: Boolean,
): VideoCapturer = app.guardianx.core.capture.CameraXVideoCapturer(
    context = context,
    lifecycleOwner = lifecycleOwner,
    lensFacing = if (front) {
        androidx.camera.core.CameraSelector.LENS_FACING_FRONT
    } else {
        androidx.camera.core.CameraSelector.LENS_FACING_BACK
    },
)
