package app.guardianx.companion

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.guardianx.core.GuardianApi
import app.guardianx.core.MediaGrantDto
import app.guardianx.core.MediaSessionDto
import app.guardianx.core.MediaTypes
import app.guardianx.core.SessionStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import java.util.TimeZone

/**
 * The Companion (child device).
 *
 * Pairing is two-sided: the parent creates a one-time code, this app redeems it, and
 * the person holding the phone confirms the link. Live sessions are requested by the
 * parent but only ever start from an explicit tap here.
 */
class MainActivity : ComponentActivity() {

    private lateinit var store: SessionStore
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private var baseUrl by mutableStateOf(SessionStore.DEFAULT_BASE_URL)
    private var code by mutableStateOf("")
    private var linked by mutableStateOf(false)
    private var review by mutableStateOf<Pair<String, String>?>(null)
    private var consents by mutableStateOf<Map<String, Boolean>>(emptyMap())
    private var deviceLabel by mutableStateOf("")
    private var message by mutableStateOf<String?>(null)
    private var busy by mutableStateOf(false)
    private var pendingShare by mutableStateOf<Pair<String, String>?>(null)
    private var grants by mutableStateOf<Map<String, MediaGrantDto>>(emptyMap())
    private var pendingLocationConsent by mutableStateOf(false)

    private val projectionLauncher =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            val target = pendingShare
            pendingShare = null
            if (target == null) return@registerForActivityResult
            if (result.resultCode == Activity.RESULT_OK && result.data != null) {
                ShareService.start(this, target.first, target.second, result.data)
            } else {
                message = "Screen sharing was declined, so nothing was captured."
            }
        }

    private val capturePermissions =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
            val target = pendingShare
            pendingShare = null
            if (target == null) return@registerForActivityResult
            if (granted.isNotEmpty() && granted.values.all { it }) {
                startSharing(target.first, target.second)
            } else {
                message = "Permission was denied, so sharing cannot start."
            }
        }

    private val notificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    /** Android location permission comes first; only then does the phone report a position. */
    private val locationPermissions =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
            if (!pendingLocationConsent) return@registerForActivityResult
            pendingLocationConsent = false
            if (granted.values.any { it }) {
                setConsent("location", true)
                MonitoringService.start(this)
            } else {
                message = "Android did not allow location, so the live map stays off."
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = SessionStore(this)
        baseUrl = store.baseUrl
        linked = store.deviceToken != null
        deviceLabel = store.deviceLabel ?: Build.MODEL
        if (linked) {
            MonitoringService.start(this)
            refreshDevice()
            refreshSessions()
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }

        setContent {
            GuardianXTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    Column(
                        Modifier
                            .fillMaxSize()
                            .verticalScroll(rememberScrollState())
                            .padding(20.dp),
                        verticalArrangement = Arrangement.spacedBy(14.dp),
                    ) {
                        Text("GuardianX Child", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
                        Text(
                            if (linked) "Linked as $deviceLabel" else "Pair this phone with your family",
                            style = MaterialTheme.typography.bodyMedium,
                        )
                        message?.let { Text(it, color = MaterialTheme.colorScheme.secondary) }
                        if (linked) LinkedContent() else PairingContent()
                        Spacer(Modifier.height(4.dp))
                        HorizontalDivider()
                        Text(
                            "Nothing is captured without your approval. Android shows a notification for as long " +
                                "as the microphone, camera or screen is in use, and you can stop a live view at any time. " +
                                "No recording is made on this device or on the server.",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            }
        }
    }

    // ---------------------------------------------------------------- pairing

    @Composable
    private fun PairingContent() {
        Card {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                val current = review
                if (current == null) {
                    OutlinedTextField(
                        value = baseUrl,
                        onValueChange = { baseUrl = it },
                        label = { Text("Server URL") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = code,
                        onValueChange = { code = it.uppercase() },
                        label = { Text("Pairing code") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text(
                        "Ask the parent for a one-time code from the GuardianX Parent app.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                    Button(onClick = { enroll() }, enabled = !busy && code.isNotBlank()) {
                        Text(if (busy) "Checking…" else "Continue")
                    }
                } else {
                    val (enrollmentId, family) = current
                    Text("Join $family?", style = MaterialTheme.typography.titleMedium)
                    Text(
                        "This phone will be able to receive live-view requests. You can approve or decline each one.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Button(onClick = { confirmEnrollment(enrollmentId) }, enabled = !busy) { Text("Approve link") }
                        OutlinedButton(onClick = { review = null }) { Text("Cancel") }
                    }
                }
            }
        }
    }

    private fun enroll() {
        busy = true
        message = null
        store.baseUrl = baseUrl
        scope.launch {
            try {
                val response = GuardianApi(store.baseUrl).enroll(
                    code = code.trim(),
                    label = Build.MODEL,
                    model = Build.MODEL,
                    osVersion = "Android ${Build.VERSION.RELEASE}",
                    timezone = TimeZone.getDefault().id,
                )
                if (response.enrollment_id.isBlank()) {
                    message = "That code could not be used."
                } else {
                    review = response.enrollment_id to response.family_name
                }
            } catch (error: Throwable) {
                message = error.message ?: "Could not reach the server"
            } finally {
                busy = false
            }
        }
    }

    private fun confirmEnrollment(enrollmentId: String) {
        busy = true
        scope.launch {
            try {
                val api = GuardianApi(store.baseUrl)
                val decision = api.decideEnrollment(enrollmentId, approve = true)
                val token = decision.device_token
                if (token.isNullOrBlank()) {
                    message = "The link was not approved."
                } else {
                    store.deviceToken = token
                    store.deviceId = decision.device_id
                    store.deviceLabel = Build.MODEL
                    deviceLabel = Build.MODEL
                    linked = true
                    review = null
                    MonitoringService.start(this@MainActivity)
                    refreshDevice()
                    refreshSessions()
                }
            } catch (error: Throwable) {
                message = error.message ?: "Could not complete pairing"
            } finally {
                busy = false
            }
        }
    }

    // ---------------------------------------------------------------- linked

    @Composable
    private fun LinkedContent() {
        val sessions by CompanionState.sessions.collectAsStateWithLifecycle()
        val status by CompanionState.status.collectAsStateWithLifecycle()
        val sharing by CompanionState.sharing.collectAsStateWithLifecycle()
        val stillLinked by CompanionState.linked.collectAsStateWithLifecycle()

        Card {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(status, style = MaterialTheme.typography.titleMedium)
                if (!stillLinked) {
                    Text("The parent app removed this device from the family.", color = MaterialTheme.colorScheme.secondary)
                }
                CompanionState.lastError.collectAsStateWithLifecycle().value?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.secondary)
                }
            }
        }

        val pending = sessions.firstOrNull { it.status == "WAITING_FOR_DEVICE" }
        val active = sessions.firstOrNull { it.status == "ACTIVE" }
        when {
            pending != null -> RequestCard(pending)
            active != null -> ActiveCard(active, sharing)
            else -> Text("No live-view requests right now.", style = MaterialTheme.typography.bodyMedium)
        }

        ConsentCard()

        StandingAccessCard()

        OutlinedButton(onClick = { unlink() }) { Text("Unlink this phone") }
    }

    @Composable
    private fun RequestCard(session: MediaSessionDto) {
        // A camera-or-screen-with-sound session needs two switches on.
        val categories = MediaTypes.consentCategories(session.type)
        val allowed = MediaTypes.allowed(session.type, consents)
        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("${MediaTypes.label(session.type)} request", fontWeight = FontWeight.Bold)
                Text(
                    session.purpose.ifBlank {
                        "A family member wants a live view of your ${MediaTypes.label(session.type).lowercase()}."
                    },
                )
                Text(
                    "Ends automatically after ${session.max_duration_s / 60} min. You can stop at any time.",
                    style = MaterialTheme.typography.bodySmall,
                )
                if (!allowed) {
                    Text(
                        "Turn on ${categories.joinToString(" and ")} sharing below before approving.",
                        color = MaterialTheme.colorScheme.secondary,
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = { decide(session.id, approve = true) }, enabled = allowed && !busy) {
                        Text("Approve once")
                    }
                    OutlinedButton(onClick = { decide(session.id, approve = false) }, enabled = !busy) {
                        Text("Decline")
                    }
                }
                OutlinedButton(
                    onClick = { decide(session.id, approve = true, rememberHours = 1) },
                    enabled = allowed && !busy,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("Approve · don't ask again for an hour")
                }
            }
        }
    }

    @Composable
    private fun ActiveCard(session: MediaSessionDto, sharingId: String?) {
        val categories = MediaTypes.consentCategories(session.type)
        val allowed = MediaTypes.allowed(session.type, consents)
        val isSharing = sharingId == session.id
        Card {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("${MediaTypes.label(session.type)} session approved", fontWeight = FontWeight.Bold)
                if (isSharing) {
                    Text(
                        "Live. Android is showing the capture notification for this session.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                    Button(onClick = { endSharing() }) { Text("Stop sharing") }
                } else {
                    Button(onClick = { startSharing(session.id, session.type) }, enabled = allowed) {
                        Text("Start sharing")
                    }
                    if (!allowed) {
                        Text(
                            "Turn on ${categories.joinToString(" and ")} sharing below first.",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.secondary,
                        )
                    }
                }
            }
        }
    }

    @Composable
    private fun ConsentCard() {
        val items = listOf(
            "location" to "Share my location",
            "screen" to "Share my screen",
            "camera" to "Share my camera",
            "microphone" to "Share my microphone",
        )
        Card {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("What this phone may share", fontWeight = FontWeight.Bold)
                items.forEach { (category, label) ->
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                        Switch(
                            checked = consents[category] == true,
                            onCheckedChange = { on ->
                                if (category == "location" && on) requestLocationConsent()
                                else setConsent(category, on)
                            },
                        )
                    }
                }
                Text(
                    "Location is sent only while the switch is on: the newest position, about every " +
                        "20 seconds, for the family map. Nothing is kept on this phone.",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
    }

    private fun requestLocationConsent() {
        val fine = ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
        val coarse = ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_COARSE_LOCATION)
        if (fine == PackageManager.PERMISSION_GRANTED || coarse == PackageManager.PERMISSION_GRANTED) {
            setConsent("location", true)
            MonitoringService.start(this)
            return
        }
        pendingLocationConsent = true
        locationPermissions.launch(
            arrayOf(
                Manifest.permission.ACCESS_FINE_LOCATION,
                Manifest.permission.ACCESS_COARSE_LOCATION,
            )
        )
    }

    @Composable
    private fun StandingAccessCard() {
        val rows = listOf(
            "screen" to "Screen",
            "camera" to "Camera",
            "microphone" to "Microphone",
        )
        Card {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Remember my approval", fontWeight = FontWeight.Bold)
                Text(
                    "Approve once and family requests for that capability start without asking you again. " +
                        "Every session stays bounded and visible, and you can switch this off here at any time.",
                    style = MaterialTheme.typography.bodySmall,
                )
                rows.forEach { (capability, label) ->
                    val grant = grants[capability]
                    val active = grant?.active == true
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(label, style = MaterialTheme.typography.bodyMedium)
                            Text(
                                when {
                                    active && grant?.until_revoked == true -> "On until you switch it off"
                                    active ->
                                        "On until ${grant?.expires_at?.take(16)?.replace('T', ' ') ?: "it expires"}"
                                    consents[capability] != true -> "Turn on $capability sharing first"
                                    else -> "Off — every request asks you first"
                                },
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                        Switch(
                            checked = active,
                            enabled = !busy && (active || consents[capability] == true),
                            onCheckedChange = { setStandingAccess(capability, it) },
                        )
                    }
                }
                if (grants["screen"]?.active == true) {
                    Text(
                        "Android still shows its own screen-capture dialog each time sharing starts. " +
                            "That is a system requirement GuardianX cannot bypass.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.secondary,
                    )
                }
            }
        }
    }

    // ---------------------------------------------------------------- actions

    private fun refreshDevice() {
        val token = store.deviceToken ?: return
        scope.launch {
            try {
                val api = GuardianApi(store.baseUrl)
                val me = api.deviceMe(token)
                consents = me.consents
                grants = me.media_grants.associateBy { it.capability }
                me.family?.name?.let { store.familyName = it }
                me.device?.label?.let { if (it.isNotBlank()) deviceLabel = it }
            } catch (error: Throwable) {
                handleAuthError(error)
            }
        }
    }

    private fun refreshSessions() {
        val token = store.deviceToken ?: return
        scope.launch {
            try {
                val api = GuardianApi(store.baseUrl)
                CompanionState.sessions.value = api.sessionRequests(token).sessions
            } catch (error: Throwable) {
                handleAuthError(error)
            }
        }
    }

    private fun decide(sessionId: String, approve: Boolean, rememberHours: Int = 0) {
        val token = store.deviceToken ?: return
        busy = true
        scope.launch {
            try {
                val api = GuardianApi(store.baseUrl)
                api.decideSession(token, sessionId, approve, rememberHours = rememberHours)
                CompanionState.sessions.value = api.sessionRequests(token).sessions
                if (rememberHours > 0) {
                    grants = api.mediaGrants(token).grants.associateBy { it.capability }
                    message = "Approved. Requests like this will not ask again for $rememberHours h."
                }
            } catch (error: Throwable) {
                message = error.message ?: "Could not update the request"
            } finally {
                busy = false
            }
        }
    }

    private fun startSharing(sessionId: String, type: String) {
        message = null
        // Camera-with-sound asks for both permissions; screen-with-sound for the microphone.
        val required = buildList {
            if (MediaTypes.isCamera(type)) add(Manifest.permission.CAMERA)
            if (MediaTypes.hasAudio(type)) add(Manifest.permission.RECORD_AUDIO)
        }
        val missing = required.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isNotEmpty()) {
            pendingShare = sessionId to type
            capturePermissions.launch(missing.toTypedArray())
            return
        }
        if (MediaTypes.isScreen(type)) {
            val manager = ContextCompat.getSystemService(this, MediaProjectionManager::class.java)
            if (manager == null) {
                message = "This device cannot share its screen."
                return
            }
            pendingShare = sessionId to type
            projectionLauncher.launch(manager.createScreenCaptureIntent())
            return
        }
        ShareService.start(this, sessionId, type)
    }

    private fun endSharing() {
        startService(Intent(this, ShareService::class.java).setAction(ShareService.ACTION_STOP))
    }

    private fun setStandingAccess(capability: String, on: Boolean) {
        val token = store.deviceToken ?: return
        busy = true
        scope.launch {
            try {
                val api = GuardianApi(store.baseUrl)
                if (on) {
                    api.setMediaGrant(token, capability, hours = 0, maxSessionSeconds = 300)
                } else {
                    api.revokeMediaGrant(token, capability)
                }
                grants = api.mediaGrants(token).grants.associateBy { it.capability }
                message =
                    if (on) "$capability access no longer asks you each time. Switch it off here whenever you want."
                    else "$capability access asks you again."
            } catch (error: Throwable) {
                message = error.message ?: "Could not update standing access"
            } finally {
                busy = false
            }
        }
    }

    private fun setConsent(category: String, granted: Boolean) {
        val token = store.deviceToken ?: return
        consents = consents + (category to granted)
        scope.launch {
            try {
                GuardianApi(store.baseUrl).setConsent(token, category, granted)
            } catch (error: Throwable) {
                consents = consents + (category to !granted)
                message = error.message ?: "Could not update consent"
            }
        }
    }

    private fun unlink() {
        ShareService.stop(this)
        MonitoringService.stop(this)
        store.unlinkDevice()
        CompanionState.sessions.value = emptyList()
        CompanionState.sharing.value = null
        CompanionState.stopped.clear()
        grants = emptyMap()
        CompanionState.status.value = "Not linked"
        linked = false
        review = null
        code = ""
    }

    private fun handleAuthError(error: Throwable) {
        val apiError = error as? app.guardianx.core.ApiException
        if (apiError != null && (apiError.status == 401 || apiError.status == 403)) {
            unlink()
            message = "This device was unlinked. Pair it again to continue."
        } else {
            message = error.message
        }
    }
}
