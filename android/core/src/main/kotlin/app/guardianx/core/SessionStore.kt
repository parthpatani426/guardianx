package app.guardianx.core

import android.content.Context

/**
 * Local credential storage.
 *
 * Tokens live in the app's private preferences file, which Android protects with the
 * app sandbox (and, on modern devices, file-based encryption). For higher assurance,
 * wrap this file with `EncryptedSharedPreferences` or a Keystore-backed key without
 * changing any caller: everything goes through this class.
 */
class SessionStore(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("guardianx", Context.MODE_PRIVATE)

    var baseUrl: String
        get() = prefs.getString(KEY_BASE_URL, DEFAULT_BASE_URL) ?: DEFAULT_BASE_URL
        set(value) {
            prefs.edit().putString(KEY_BASE_URL, value.trim().trimEnd('/')).apply()
        }

    // parent
    var userToken: String?
        get() = prefs.getString(KEY_USER_TOKEN, null)
        set(value) = prefs.edit().putString(KEY_USER_TOKEN, value).apply()

    var userEmail: String?
        get() = prefs.getString(KEY_USER_EMAIL, null)
        set(value) = prefs.edit().putString(KEY_USER_EMAIL, value).apply()

    var familyId: String?
        get() = prefs.getString(KEY_FAMILY_ID, null)
        set(value) = prefs.edit().putString(KEY_FAMILY_ID, value).apply()

    var familyName: String?
        get() = prefs.getString(KEY_FAMILY_NAME, null)
        set(value) = prefs.edit().putString(KEY_FAMILY_NAME, value).apply()

    // companion
    var deviceToken: String?
        get() = prefs.getString(KEY_DEVICE_TOKEN, null)
        set(value) = prefs.edit().putString(KEY_DEVICE_TOKEN, value).apply()

    var deviceId: String?
        get() = prefs.getString(KEY_DEVICE_ID, null)
        set(value) = prefs.edit().putString(KEY_DEVICE_ID, value).apply()

    var deviceLabel: String?
        get() = prefs.getString(KEY_DEVICE_LABEL, null)
        set(value) = prefs.edit().putString(KEY_DEVICE_LABEL, value).apply()

    fun signOutParent() {
        prefs.edit().remove(KEY_USER_TOKEN).apply()
    }

    fun unlinkDevice() {
        prefs.edit()
            .remove(KEY_DEVICE_TOKEN)
            .remove(KEY_DEVICE_ID)
            .remove(KEY_DEVICE_LABEL)
            .apply()
    }

    companion object {
        /**
         * The server address this build was made against: the building machine's LAN
         * address, or the emulator's host loopback when no network was found. It is
         * only a starting value — both apps let you change it on the first screen.
         */
        val DEFAULT_BASE_URL: String = BuildConfig.DEFAULT_SERVER

        private const val KEY_BASE_URL = "base_url"
        private const val KEY_USER_TOKEN = "user_token"
        private const val KEY_USER_EMAIL = "user_email"
        private const val KEY_FAMILY_ID = "family_id"
        private const val KEY_FAMILY_NAME = "family_name"
        private const val KEY_DEVICE_TOKEN = "device_token"
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_DEVICE_LABEL = "device_label"
    }
}

/**
 * Session types shared by both apps.
 *
 * The `_mic` types send a picture **and** the phone's microphone in one stream, which
 * is what the web client and the backend `camera_rear_mic` / `camera_front_mic` /
 * `screen_mic` types already do.
 */
object MediaTypes {
    const val SCREEN = "screen"
    const val SCREEN_MIC = "screen_mic"
    const val CAMERA_FRONT = "camera_front"
    const val CAMERA_REAR = "camera_rear"
    const val CAMERA_FRONT_MIC = "camera_front_mic"
    const val CAMERA_REAR_MIC = "camera_rear_mic"
    const val MICROPHONE = "microphone"

    val all = listOf(
        SCREEN,
        SCREEN_MIC,
        CAMERA_FRONT,
        CAMERA_REAR,
        CAMERA_FRONT_MIC,
        CAMERA_REAR_MIC,
        MICROPHONE,
    )

    fun label(type: String): String = when (type) {
        SCREEN -> "Screen"
        SCREEN_MIC -> "Screen with sound"
        CAMERA_FRONT -> "Front camera"
        CAMERA_REAR -> "Back camera"
        CAMERA_FRONT_MIC -> "Front camera with sound"
        CAMERA_REAR_MIC -> "Back camera with sound"
        MICROPHONE -> "Microphone"
        else -> type
    }

    /** True when the session sends sound as well as, or instead of, a picture. */
    fun hasAudio(type: String): Boolean = type == MICROPHONE || type.endsWith("_mic")

    fun isScreen(type: String): Boolean = type == SCREEN || type == SCREEN_MIC

    fun isCamera(type: String): Boolean = type.startsWith("camera")

    /** Every consent switch this session needs before it may start. */
    fun consentCategories(type: String): List<String> = buildList {
        if (isScreen(type)) add("screen")
        if (isCamera(type)) add("camera")
        if (hasAudio(type)) add("microphone")
    }

    /** The single switch to name when only one is missing. */
    fun consentCategory(type: String): String = consentCategories(type).firstOrNull() ?: "screen"

    /** True only when every switch this session needs is on. */
    fun allowed(type: String, consents: Map<String, Boolean>): Boolean =
        consentCategories(type).all { consents[it] == true }
}
