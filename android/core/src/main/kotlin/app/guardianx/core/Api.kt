package app.guardianx.core

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.DeserializationStrategy
import kotlinx.serialization.SerializationStrategy
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.webrtc.PeerConnection
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * Thin HTTP client for the GuardianX API. It mirrors the browser client exactly:
 * the server accepts both a user token (parent) and a device token (companion).
 */
class ApiException(val status: Int, message: String) : Exception(message)

class GuardianApi(val baseUrl: String) {
    val root: String = baseUrl.trim().trimEnd('/')

    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    /**
     * Shared per server. The companion polls for requests on a timer, so building a
     * fresh client every time would leak a connection pool and a dispatcher per call.
     */
    val client: OkHttpClient = clientFor(root)

    // ---------------------------------------------------------------- auth

    suspend fun login(email: String, password: String): LoginResponse =
        decode(
            request("POST", "/v1/auth/login", null, encode(LoginRequest.serializer(), LoginRequest(email, password))),
            LoginResponse.serializer(),
        )

    suspend fun register(email: String, password: String, displayName: String, familyName: String): LoginResponse =
        decode(
            request(
                "POST",
                "/v1/auth/register",
                null,
                encode(
                    RegisterRequest.serializer(),
                    RegisterRequest(email, password, displayName, familyName),
                ),
            ),
            LoginResponse.serializer(),
        )

    suspend fun dashboard(token: String, familyId: String): DashboardResponse =
        decode(request("GET", "/v1/families/$familyId/dashboard", token), DashboardResponse.serializer())

    // ---------------------------------------------------------------- pairing (parent side)

    /** Mint a one-time code the child phone types to join this family. */
    suspend fun createEnrollmentToken(token: String, familyId: String): EnrollmentTokenDto =
        decode(
            request(
                "POST",
                "/v1/enrollment-tokens",
                token,
                encode(EnrollmentTokenRequest.serializer(), EnrollmentTokenRequest(family_id = familyId)),
            ),
            EnrollmentTokenDto.serializer(),
        )

    /** Follow the code: waiting / phone_joined / linked / expired / rejected. */
    suspend fun pairingStatus(token: String, tokenId: String): PairingStatusDto =
        decode(request("GET", "/v1/enrollment-tokens/$tokenId", token), PairingStatusDto.serializer())

    // ---------------------------------------------------------------- companion

    suspend fun enroll(
        code: String,
        label: String,
        model: String,
        osVersion: String,
        timezone: String,
    ): EnrollResponse = decode(
        request(
            "POST",
            "/v1/devices/enroll",
            null,
            encode(
                EnrollRequest.serializer(),
                EnrollRequest(
                    code = code,
                    model = model,
                    os_version = osVersion,
                    timezone = timezone,
                    label = label,
                    // The pairing device is always the child side of the link.
                    relationship_label = "Child device",
                ),
            ),
        ),
        EnrollResponse.serializer(),
    )

    suspend fun enrollmentReview(enrollmentId: String): EnrollmentReview =
        decode(request("GET", "/v1/devices/enroll/$enrollmentId", null), EnrollmentReview.serializer())

    suspend fun decideEnrollment(enrollmentId: String, approve: Boolean): EnrollDecisionResponse =
        decode(
            request(
                "POST",
                "/v1/devices/enroll/$enrollmentId/decision",
                null,
                encode(EnrollDecision.serializer(), EnrollDecision(if (approve) "approve" else "reject")),
            ),
            EnrollDecisionResponse.serializer(),
        )

    suspend fun deviceMe(token: String): DeviceMeResponse =
        decode(request("GET", "/v1/device/me", token), DeviceMeResponse.serializer())

    suspend fun sessionRequests(token: String): SessionsResponse =
        decode(request("GET", "/v1/device/session-requests", token), SessionsResponse.serializer())

    /**
     * Position fixes for the parent's live map. The server rejects the call until the
     * person holding this phone has switched location sharing on.
     */
    suspend fun uploadLocations(token: String, points: List<LocationPointUpload>) {
        request(
            "POST",
            "/v1/locations",
            token,
            encode(LocationUploadRequest.serializer(), LocationUploadRequest(points = points)),
        )
    }

    suspend fun heartbeat(token: String, batteryPct: Int?, charging: Boolean?) {
        request(
            "POST",
            "/v1/device/heartbeat",
            token,
            encode(HeartbeatRequest.serializer(), HeartbeatRequest(battery_pct = batteryPct, charging = charging)),
        )
    }

    suspend fun consents(token: String): ConsentsResponse =
        decode(request("GET", "/v1/device/consents", token), ConsentsResponse.serializer())

    suspend fun setConsent(token: String, category: String, granted: Boolean) {
        request(
            "POST",
            "/v1/consents",
            token,
            encode(ConsentRequest.serializer(), ConsentRequest(category, granted)),
        )
    }

    // ------------------------------------------------------- standing access

    /** What this phone has already approved, so it can be shown and withdrawn. */
    suspend fun mediaGrants(token: String): MediaGrantsResponse =
        decode(request("GET", "/v1/device/media-grants", token), MediaGrantsResponse.serializer())

    /**
     * Approve a capability once instead of once per request.
     *
     * `hours = 0` means "until I switch it off"; `maxSessionSeconds` keeps every
     * individual session bounded even while that standing access is on.
     */
    suspend fun setMediaGrant(
        token: String,
        capability: String,
        hours: Int = 0,
        maxSessionSeconds: Int = 300,
    ): MediaGrantDto = decode(
        request(
            "POST",
            "/v1/device/media-grants",
            token,
            encode(
                MediaGrantRequest.serializer(),
                MediaGrantRequest(capability = capability, hours = hours, max_session_seconds = maxSessionSeconds),
            ),
        ),
        MediaGrantDto.serializer(),
    )

    suspend fun revokeMediaGrant(token: String, capability: String): MediaGrantDto = decode(
        request("DELETE", "/v1/device/media-grants/$capability", token),
        RevokeGrantResponse.serializer(),
    ).grant

    // ---------------------------------------------------------------- sessions

    suspend fun createSession(
        token: String,
        deviceId: String,
        type: String,
        purpose: String,
        minutes: Int,
    ): MediaSessionDto = decode(
        request(
            "POST",
            "/v1/media-sessions",
            token,
            encode(
                CreateSessionRequest.serializer(),
                CreateSessionRequest(device_id = deviceId, type = type, purpose = purpose, duration_minutes = minutes),
            ),
        ),
        MediaSessionDto.serializer(),
    )

    suspend fun listSessions(token: String, familyId: String): SessionsResponse =
        decode(request("GET", "/v1/families/$familyId/media-sessions", token), SessionsResponse.serializer())

    suspend fun session(token: String, sessionId: String): MediaSessionDto =
        decode(request("GET", "/v1/media-sessions/$sessionId", token), MediaSessionDto.serializer())

    suspend fun decideSession(
        token: String,
        sessionId: String,
        approve: Boolean,
        reason: String = "",
        rememberHours: Int = 0,
    ): SessionDecisionResponse =
        decode(
            request(
                "POST",
                "/v1/media-sessions/$sessionId/decision",
                token,
                encode(
                    DecisionRequest.serializer(),
                    DecisionRequest(
                        decision = if (approve) "approve" else "deny",
                        reason = reason,
                        remember_hours = if (approve) rememberHours else 0,
                    ),
                ),
            ),
            SessionDecisionResponse.serializer(),
        )

    suspend fun stopSession(token: String, sessionId: String) {
        request("POST", "/v1/media-sessions/$sessionId/stop", token, "{}")
    }

    // ---------------------------------------------------------------- transport

    private suspend fun request(method: String, path: String, token: String?, body: String? = null): String =
        withContext(Dispatchers.IO) {
            val builder = Request.Builder().url(root + path)
            token?.let { builder.header("Authorization", "Bearer $it") }
            val payload = body?.toRequestBody(JSON_MEDIA)
            when (method) {
                "GET" -> builder.get()
                "POST" -> builder.post(payload ?: EMPTY_BODY)
                "PUT" -> builder.put(payload ?: EMPTY_BODY)
                "DELETE" -> builder.delete()
                else -> throw IllegalArgumentException("Unsupported method $method")
            }
            client.newCall(builder.build()).execute().use { response ->
                val text = response.body?.string().orEmpty()
                if (!response.isSuccessful) {
                    throw ApiException(response.code, detail(text) ?: "Request failed (${response.code})")
                }
                text
            }
        }

    private fun detail(text: String): String? = runCatching {
        val element = Json.parseToJsonElement(text) as? JsonObject ?: return@runCatching null
        when (val value: JsonElement? = element["detail"]) {
            is JsonPrimitive -> value.content
            is JsonArray -> value.joinToString("; ") { item ->
                ((item as? JsonObject)?.get("msg") as? JsonPrimitive)?.content.orEmpty()
            }
            else -> null
        }
    }.getOrNull()

    private fun <T> encode(serializer: SerializationStrategy<T>, value: T): String = json.encodeToString(serializer, value)

    private fun <T> decode(text: String, serializer: DeserializationStrategy<T>): T = json.decodeFromString(serializer, text)

    companion object {
        private val JSON_MEDIA = "application/json; charset=utf-8".toMediaType()
        private val EMPTY_BODY = "{}".toRequestBody(JSON_MEDIA)

        private val clients = java.util.concurrent.ConcurrentHashMap<String, OkHttpClient>()

        fun clientFor(root: String): OkHttpClient = clients.getOrPut(root) {
            OkHttpClient.Builder()
                .connectTimeout(20, TimeUnit.SECONDS)
                .readTimeout(30, TimeUnit.SECONDS)
                .pingInterval(20, TimeUnit.SECONDS)
                .build()
        }

        /** Same query-string token the browser client uses for the signalling socket. */
        fun signalUrl(baseUrl: String, sessionId: String, token: String): String {
            val root = baseUrl.trim().trimEnd('/')
                .replaceFirst("https://", "wss://")
                .replaceFirst("http://", "ws://")
            return "$root/v1/media-sessions/$sessionId/ws?token=${URLEncoder.encode(token, "UTF-8")}"
        }
    }
}

// ------------------------------------------------------------------ wire models

@Serializable
data class LoginRequest(val email: String, val password: String)

@Serializable
data class RegisterRequest(
    val email: String,
    val password: String,
    val display_name: String,
    val family_name: String,
)

@Serializable
data class UserDto(val id: String = "", val email: String = "", val display_name: String = "")

@Serializable
data class FamilyDto(val id: String = "", val name: String = "", val role: String = "member")

@Serializable
data class LoginResponse(
    val token: String = "",
    val user: UserDto = UserDto(),
    val families: List<FamilyDto> = emptyList(),
)

@Serializable
data class EnrollRequest(
    val code: String,
    val platform: String = "android",
    val model: String = "",
    val os_version: String = "",
    val app_version: String = "1.0.0",
    val timezone: String = "UTC",
    val label: String = "Child device",
    val relationship_label: String = "Child device",
)

@Serializable
data class EnrollmentTokenRequest(val family_id: String)

@Serializable
data class EnrollmentTokenDto(
    val id: String = "",
    val code: String = "",
    val connect_url: String = "",
    val expires_at: String? = null,
    val ttl_minutes: Int = 15,
)

@Serializable
data class PairingDevice(val id: String = "", val label: String = "", val platform: String = "")

@Serializable
data class PairingStatusDto(
    val id: String = "",
    val code: String = "",
    val status: String = "",
    val expires_at: String? = null,
    val device: PairingDevice? = null,
)

@Serializable
data class EnrollResponse(
    val enrollment_id: String = "",
    val device_id: String = "",
    val family_name: String = "",
    val approval_expires_at: String? = null,
    val status: String = "",
)

@Serializable
data class EnrollmentReview(
    val enrollment_id: String = "",
    val family_name: String = "",
    val expired: Boolean = false,
    val status: String = "",
)

@Serializable
data class EnrollDecision(val decision: String)

@Serializable
data class EnrollDecisionResponse(
    val status: String = "",
    val device_id: String? = null,
    val device_token: String? = null,
)

@Serializable
data class DeviceSelf(val id: String = "", val label: String = "", val status: String = "")

@Serializable
data class FamilyRef(val id: String = "", val name: String = "")

@Serializable
data class DeviceMeResponse(
    val device: DeviceSelf? = null,
    val family: FamilyRef? = null,
    val consents: Map<String, Boolean> = emptyMap(),
    val media_grants: List<MediaGrantDto> = emptyList(),
)

@Serializable
data class HeartbeatRequest(
    val battery_pct: Int? = null,
    val charging: Boolean? = null,
    val app_version: String = "1.0.0",
    val timezone: String? = null,
)

@Serializable
data class ConsentDto(val category: String = "", val granted: Boolean = false)

@Serializable
data class ConsentsResponse(val consents: List<ConsentDto> = emptyList())

@Serializable
data class ConsentRequest(val category: String, val granted: Boolean)

@Serializable
data class MediaSessionDto(
    val id: String = "",
    val device_id: String = "",
    val type: String = "screen",
    val status: String = "",
    val purpose: String = "",
    val max_duration_s: Int = 300,
    val requested_at: String? = null,
    val approval_expires_at: String? = null,
    val approved_at: String? = null,
    val started_at: String? = null,
    val ended_at: String? = null,
    val device_label: String? = null,
    val auto_approved: Boolean = false,
    val grant_id: String? = null,
) {
    val isOpen: Boolean get() = status == "WAITING_FOR_DEVICE" || status == "ACTIVE"
}

@Serializable
data class SessionsResponse(val sessions: List<MediaSessionDto> = emptyList())

@Serializable
data class CreateSessionRequest(
    val device_id: String,
    val type: String,
    val purpose: String = "",
    val duration_minutes: Int = 5,
)

@Serializable
data class DecisionRequest(
    val decision: String,
    val reason: String = "",
    val remember_hours: Int = 0,
)

@Serializable
data class MediaGrantDto(
    val id: String = "",
    val device_id: String = "",
    val capability: String = "",
    val status: String = "",
    val active: Boolean = false,
    val consent_on: Boolean = true,
    val max_session_seconds: Int = 300,
    val granted_at: String? = null,
    val expires_at: String? = null,
    val until_revoked: Boolean = false,
    val last_used_at: String? = null,
    val revoked_at: String? = null,
    val revoked_reason: String = "",
)

@Serializable
data class MediaGrantsResponse(
    val grants: List<MediaGrantDto> = emptyList(),
    val capabilities: List<String> = emptyList(),
)

@Serializable
data class MediaGrantRequest(
    val capability: String,
    val hours: Int = 0,
    val max_session_seconds: Int = 300,
)

@Serializable
data class RevokeGrantResponse(val ok: Boolean = false, val grant: MediaGrantDto = MediaGrantDto())

@Serializable
data class SessionDecisionResponse(val status: String = "", val session: MediaSessionDto? = null)

@Serializable
data class LocationPointUpload(
    val latitude: Double,
    val longitude: Double,
    val accuracy_m: Double? = null,
    val captured_at: String? = null,
    val event_id: String? = null,
)

@Serializable
data class LocationUploadRequest(val points: List<LocationPointUpload> = emptyList())

@Serializable
data class LocationDto(
    val lat: Double = 0.0,
    val lon: Double = 0.0,
    val accuracy_m: Double? = null,
    val captured_at: String? = null,
)

@Serializable
data class DeviceDto(
    val id: String = "",
    val label: String = "",
    val model: String = "",
    val os_version: String = "",
    val status: String = "active",
    val online: Boolean = false,
    val battery_pct: Int? = null,
    val last_seen_at: String? = null,
    val pending_sessions: Int = 0,
    val latest_location: LocationDto? = null,
    val consents: Map<String, Boolean> = emptyMap(),
)

@Serializable
data class DashboardResponse(
    val family: FamilyDto? = null,
    val devices: List<DeviceDto> = emptyList(),
)

@Serializable
data class IceServerDto(
    val urls: JsonElement? = null,
    val username: String? = null,
    val credential: String? = null,
) {
    fun toIceServer(): PeerConnection.IceServer? {
        val list: List<String> = when (val value = urls) {
            is JsonPrimitive -> listOf(value.content)
            is JsonArray -> value.mapNotNull { (it as? JsonPrimitive)?.content }
            else -> emptyList()
        }
        if (list.isEmpty()) return null
        val builder = PeerConnection.IceServer.builder(list)
        username?.let { builder.setUsername(it) }
        credential?.let { builder.setPassword(it) }
        return builder.createIceServer()
    }
}

@Serializable
data class IceCandidateDto(
    val candidate: String = "",
    val sdpMid: String? = null,
    val sdpMLineIndex: Int? = null,
)

/**
 * One signalling frame. The server sends `{"type":"joined", ...}` once, then relays
 * `{"kind":"offer"|"answer"|"ice"|"bye", ...}` frames between the two peers.
 */
@Serializable
data class SignalMessage(
    val type: String? = null,
    val kind: String? = null,
    val sdp: String? = null,
    val role: String? = null,
    val session_type: String? = null,
    val candidate: IceCandidateDto? = null,
    val ice_servers: List<IceServerDto> = emptyList(),
)
