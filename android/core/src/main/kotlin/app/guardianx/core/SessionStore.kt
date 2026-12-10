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

/** Labels shared by both apps. */
object MediaTypes {
    const val SCREEN = "screen"
    const val CAMERA_FRONT = "camera_front"
    const val CAMERA_REAR = "camera_rear"
    const val MICROPHONE = "microphone"

    val all = listOf(SCREEN, CAMERA_FRONT, CAMERA_REAR, MICROPHONE)

    fun label(type: String): String = when (type) {
        SCREEN -> "Screen"
        CAMERA_FRONT -> "Front camera"
        CAMERA_REAR -> "Back camera"
        MICROPHONE -> "Microphone"
        else -> type
    }

    fun consentCategory(type: String): String = when (type) {
        CAMERA_FRONT, CAMERA_REAR -> "camera"
        MICROPHONE -> "microphone"
        else -> "screen"
    }
}
