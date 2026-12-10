package app.guardianx.core

import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

/**
 * The signalling channel for one media session.
 *
 * It carries SDP offers/answers and ICE candidates only. Media never travels over
 * this socket: once ICE completes, audio/video flow directly between the phones
 * (or through the TURN relay the server handed out).
 */
class SignalChannel(
    private val url: String,
    private val client: OkHttpClient,
    private val onMessage: (SignalMessage) -> Unit,
    private val onClosed: (Int, String) -> Unit,
) {
    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
    private var socket: WebSocket? = null

    fun connect() {
        val request = Request.Builder().url(url).build()
        socket = client.newWebSocket(
            request,
            object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) {
                    val message = runCatching {
                        json.decodeFromString(SignalMessage.serializer(), text)
                    }.getOrNull() ?: return
                    onMessage(message)
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    onClosed(code, reason)
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    onClosed(0, t.message ?: "socket failure")
                }
            },
        )
    }

    fun send(message: SignalMessage): Boolean {
        val text = json.encodeToString(SignalMessage.serializer(), message)
        return socket?.send(text) ?: false
    }

    fun close() {
        val current = socket ?: return
        socket = null
        current.close(1000, "bye")
    }
}
