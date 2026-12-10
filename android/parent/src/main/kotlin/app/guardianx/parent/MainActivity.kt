package app.guardianx.parent

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.clickable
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
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import app.guardianx.core.ApiException
import app.guardianx.core.DeviceDto
import app.guardianx.core.FamilyChannel
import app.guardianx.core.GuardianApi
import app.guardianx.core.MediaSessionDto
import app.guardianx.core.MediaTypes
import app.guardianx.core.SessionStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * The parent console: devices, live-view requests and the entry point to watching.
 *
 * The parent can only *ask*. Every session stays WAITING_FOR_DEVICE until the person
 * holding the phone approves it on their screen.
 */
class MainActivity : ComponentActivity() {

    private lateinit var store: SessionStore
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private var baseUrl by mutableStateOf(SessionStore.DEFAULT_BASE_URL)
    private var email by mutableStateOf("")
    private var password by mutableStateOf("")
    private var signedIn by mutableStateOf(false)
    private var busy by mutableStateOf(false)
    private var message by mutableStateOf<String?>(null)
    private var familyName by mutableStateOf("")
    private var devices by mutableStateOf<List<DeviceDto>>(emptyList())
    private var sessions by mutableStateOf<List<MediaSessionDto>>(emptyList())
    private var requestFor by mutableStateOf<DeviceDto?>(null)
    private var refreshing = false
    private var channel: FamilyChannel? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = SessionStore(this)
        baseUrl = store.baseUrl
        email = store.userEmail.orEmpty()
        familyName = store.familyName.orEmpty()
        signedIn = store.userToken != null && store.familyId != null
        if (signedIn) {
            refresh()
            startEvents()
        }

        setContent {
            GuardianXTheme {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                    if (signedIn) Dashboard() else SignIn()
                }
            }
        }
    }

    // ---------------------------------------------------------------- sign in

    @Composable
    private fun SignIn() {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text("GuardianX Parent", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
            Text(
                "Sign in with the account that owns the family. Live views always need the other phone's approval.",
                style = MaterialTheme.typography.bodySmall,
            )
            message?.let { Text(it, color = MaterialTheme.colorScheme.secondary) }
            Card {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    OutlinedTextField(
                        value = baseUrl,
                        onValueChange = { baseUrl = it },
                        label = { Text("Server URL") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = email,
                        onValueChange = { email = it },
                        label = { Text("Email") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = password,
                        onValueChange = { password = it },
                        label = { Text("Password") },
                        singleLine = true,
                        visualTransformation = PasswordVisualTransformation(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Button(onClick = { signIn() }, enabled = !busy && email.isNotBlank() && password.isNotBlank()) {
                        Text(if (busy) "Signing in…" else "Sign in")
                    }
                }
            }
        }
    }

    private fun signIn() {
        busy = true
        message = null
        store.baseUrl = baseUrl
        scope.launch {
            try {
                val api = GuardianApi(store.baseUrl)
                val response = api.login(email.trim(), password)
                val family = response.families.firstOrNull()
                if (family == null) {
                    message = "This account is not part of a family yet."
                } else {
                    store.userToken = response.token
                    store.userEmail = response.user.email
                    store.familyId = family.id
                    store.familyName = family.name
                    familyName = family.name
                    password = ""
                    signedIn = true
                    refresh()
                    startEvents()
                }
            } catch (error: Throwable) {
                message = error.message ?: "Could not sign in"
            } finally {
                busy = false
            }
        }
    }

    // ---------------------------------------------------------------- dashboard

    @Composable
    private fun Dashboard() {
        // The event socket drives the live updates; this is only a safety net for a
        // dropped connection or a missed frame.
        LaunchedEffect(signedIn) {
            while (signedIn) {
                refresh()
                delay(20_000)
            }
        }

        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(familyName.ifBlank { "Your family" }, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
                    Text(store.userEmail.orEmpty(), style = MaterialTheme.typography.bodySmall)
                }
                TextButton(onClick = { signOut() }) { Text("Sign out") }
            }
            message?.let { Text(it, color = MaterialTheme.colorScheme.secondary) }
            HorizontalDivider()

            if (devices.isEmpty()) {
                Text("No devices are linked yet. Install GuardianX Companion on the other phone and pair it with a code from the web console.")
            } else {
                devices.forEach { device -> DeviceCard(device) }
            }

            Text(
                "Media is peer-to-peer and never stored on the server. A live view stops automatically when its time is up or either side ends it.",
                style = MaterialTheme.typography.bodySmall,
            )
        }

        requestFor?.let { device -> RequestDialog(device) }
    }

    @Composable
    private fun DeviceCard(device: DeviceDto) {
        val open = sessions.firstOrNull { it.device_id == device.id && it.isOpen }
        Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(device.label.ifBlank { "Device" }, fontWeight = FontWeight.Bold)
                Text(
                    buildString {
                        append(device.model.ifBlank { "Android" })
                        append(" · ")
                        append(if (device.online) "online" else "not reachable")
                        device.battery_pct?.let { append(" · battery $it%") }
                    },
                    style = MaterialTheme.typography.bodySmall,
                )
                if (!device.consents["camera"].orDefaultFalse() && !device.consents["screen"].orDefaultFalse()) {
                    Text(
                        "This phone has not enabled screen or camera sharing yet.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.secondary,
                    )
                }
                when {
                    open == null -> Button(onClick = { requestFor = device }) { Text("Request live view") }
                    open.status == "WAITING_FOR_DEVICE" -> {
                        Text("Waiting for ${device.label.ifBlank { "the device" }} to approve…")
                        OutlinedButton(onClick = { cancel(open.id) }) { Text("Cancel request") }
                    }
                    open.status == "ACTIVE" -> {
                        Text("Approved · ${MediaTypes.label(open.type)}", color = MaterialTheme.colorScheme.primary)
                        Button(onClick = { openLive(open) }) { Text("Watch live") }
                        OutlinedButton(onClick = { cancel(open.id) }) { Text("End session") }
                    }
                }
            }
        }
    }

    @Composable
    private fun RequestDialog(device: DeviceDto) {
        var type by mutableStateOf(MediaTypes.SCREEN)
        var minutes by mutableStateOf(5)
        var purpose by mutableStateOf("")

        AlertDialog(
            onDismissRequest = { requestFor = null },
            title = { Text("Request a live view") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "${device.label.ifBlank { "The device" }} has to approve this on its screen. " +
                            "Android shows a capture notification while it runs, and the phone can stop it at any moment.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                    MediaTypes.all.forEach { option ->
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .clickable { type = option },
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            RadioButton(selected = type == option, onClick = { type = option })
                            Text(MediaTypes.label(option))
                        }
                    }
                    Spacer(Modifier.height(4.dp))
                    Text("Duration", style = MaterialTheme.typography.labelLarge)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf(5, 10, 20).forEach { option ->
                            FilterChip(
                                selected = minutes == option,
                                onClick = { minutes = option },
                                label = { Text("$option min") },
                            )
                        }
                    }
                    OutlinedTextField(
                        value = purpose,
                        onValueChange = { purpose = it },
                        label = { Text("Reason shown on their phone") },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = { create(device, type, minutes, purpose) }) { Text("Send request") }
            },
            dismissButton = { TextButton(onClick = { requestFor = null }) { Text("Cancel") } },
        )
    }

    // ---------------------------------------------------------------- actions

    /** Instant updates: a request, an approval or an ended session lands here first. */
    private fun startEvents() {
        val token = store.userToken ?: return
        val familyId = store.familyId ?: return
        channel?.stop()
        channel = FamilyChannel(
            baseUrl = store.baseUrl,
            client = GuardianApi(store.baseUrl).client,
            token = token,
            familyId = familyId,
            onEvent = {
                scope.launch {
                    delay(150)
                    refresh()
                }
            },
        ).also { it.start() }
    }

    override fun onResume() {
        super.onResume()
        if (signedIn) {
            refresh()
            if (channel == null) startEvents()
        }
    }

    override fun onDestroy() {
        channel?.stop()
        channel = null
        scope.cancel()
        super.onDestroy()
    }

    private fun refresh() {
        val token = store.userToken ?: return
        val familyId = store.familyId ?: return
        if (refreshing) return
        refreshing = true
        scope.launch {
            try {
                val api = GuardianApi(store.baseUrl)
                val dashboard = api.dashboard(token, familyId)
                devices = dashboard.devices
                familyName = dashboard.family?.name ?: familyName
                sessions = api.listSessions(token, familyId).sessions
            } catch (error: Throwable) {
                if (error is ApiException && error.status == 401) {
                    store.signOutParent()
                    signedIn = false
                    message = "Your session expired. Sign in again."
                } else {
                    message = error.message
                }
            } finally {
                refreshing = false
            }
        }
    }

    private fun create(device: DeviceDto, type: String, minutes: Int, purpose: String) {
        val token = store.userToken ?: return
        requestFor = null
        message = null
        scope.launch {
            try {
                val created = GuardianApi(store.baseUrl)
                    .createSession(token, device.id, type, purpose, minutes)
                refresh()
                if (created.status == "ACTIVE") {
                    // Standing access: the phone already approved this capability, so the
                    // session is live and there is nothing to wait for.
                    message = "Standing access is on — the session started without asking again."
                    openLive(created)
                }
            } catch (error: Throwable) {
                message = when {
                    error is ApiException && error.status == 409 -> "A session is already pending or active on that device."
                    else -> error.message ?: "Could not send the request"
                }
            }
        }
    }

    private fun cancel(sessionId: String) {
        val token = store.userToken ?: return
        scope.launch {
            try {
                GuardianApi(store.baseUrl).stopSession(token, sessionId)
                refresh()
            } catch (error: Throwable) {
                message = error.message
            }
        }
    }

    private fun openLive(session: MediaSessionDto) {
        startActivity(
            Intent(this, LiveViewActivity::class.java)
                .putExtra(LiveViewActivity.EXTRA_SESSION_ID, session.id)
                .putExtra(LiveViewActivity.EXTRA_TYPE, session.type)
                .putExtra(LiveViewActivity.EXTRA_LABEL, session.device_label ?: "Device"),
        )
    }

    private fun signOut() {
        channel?.stop()
        channel = null
        store.signOutParent()
        signedIn = false
        devices = emptyList()
        sessions = emptyList()
    }

    private fun Boolean?.orDefaultFalse(): Boolean = this == true
}
