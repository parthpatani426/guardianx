package app.guardianx.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.net.URLEncoder
import java.util.concurrent.CountDownLatch

/**
 * The family event socket (`/v1/ws`).
 *
 * REST stays the source of truth: this channel only says *when* something changed, so
 * a request, an approval or an end-of-session shows up in the same second instead of
 * on the next poll. It carries no media and no patient data — just the event name.
 *
 * It reconnects by itself and is safe to start and stop as the UI comes and goes.
 */
class FamilyChannel(
    baseUrl: String,
    private val client: OkHttpClient,
    private val token: String,
    private val familyId: String,
    private val onEvent: (String) -> Unit,
    private val onConnection: (Boolean) -> Unit = {},
) {
    private val url: String = run {
        val root = baseUrl.trim().trimEnd('/')
            .replaceFirst("https://", "wss://")
            .replaceFirst("http://", "ws://")
        "$root/v1/ws?token=${URLEncoder.encode(token, "UTF-8")}" +
            "&family_id=${URLEncoder.encode(familyId, "UTF-8")}"
    }

    private val json = Json { ignoreUnknownKeys = true }

    @Volatile
    private var stopped = true

    @Volatile
    private var socket: WebSocket? = null

    @Volatile
    private var waiting: CountDownLatch? = null

    private var thread: Thread? = null

    fun start() {
        if (thread != null) return
        stopped = false
        thread = Thread({ loop() }, "gx-family-events").apply {
            isDaemon = true
            start()
        }
    }

    fun stop() {
        stopped = true
        runCatching { socket?.close(1000, "bye") }
        socket = null
        waiting?.countDown()
        waiting = null
        thread = null
    }

    private fun loop() {
        while (!stopped) {
            val latch = CountDownLatch(1)
            waiting = latch
            try {
                val request = Request.Builder().url(url).build()
                socket = client.newWebSocket(request, listener(latch))
                latch.await()
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
                return
            } catch (_: Throwable) {
                // Fall through to the retry delay; the console keeps its polling fallback.
            } finally {
                socket = null
                waiting = null
            }
            if (stopped) return
            onConnection(false)
            try {
                Thread.sleep(RETRY_MS)
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
                return
            }
        }
    }

    private fun listener(latch: CountDownLatch) = object : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            onConnection(true)
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            val type = runCatching {
                val element = json.parseToJsonElement(text) as? JsonObject
                element?.get("type")?.jsonPrimitive?.contentOrNull
            }.getOrNull()
            // "ready" is the handshake, not a change.
            if (type != null && type != "ready") onEvent(type)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            latch.countDown()
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            latch.countDown()
        }
    }

    companion object {
        private const val RETRY_MS = 2_000L
    }
}
