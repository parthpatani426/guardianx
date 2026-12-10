package app.guardianx.companion

import app.guardianx.core.MediaSessionDto
import kotlinx.coroutines.flow.MutableStateFlow

/**
 * State shared between the foreground services, the UI and the notification layer.
 * The services own the network calls; the UI only observes and issues user actions.
 */
object CompanionState {
    /** Open requests and the currently active session, as last reported by the server. */
    val sessions = MutableStateFlow<List<MediaSessionDto>>(emptyList())

    /** Session id currently being captured on this device, if any. */
    val sharing = MutableStateFlow<String?>(null)

    /** Human-readable connection state, shown in the app and in the notification. */
    val status = MutableStateFlow("Not linked")

    /** False when the server rejects our device credentials (revoked by a parent). */
    val linked = MutableStateFlow(true)

    val lastError = MutableStateFlow<String?>(null)

    /**
     * Sessions this phone ended itself. Standing access means the server would consider
     * them live until it hears back, so the poller must not auto-restart one the user
     * has just stopped.
     */
    val stopped: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    fun pending(): MediaSessionDto? = sessions.value.firstOrNull { it.status == "WAITING_FOR_DEVICE" }

    fun active(): MediaSessionDto? = sessions.value.firstOrNull { it.status == "ACTIVE" }
}
