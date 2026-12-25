package app.guardianx.companion

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Bundle
import android.os.Looper
import androidx.core.content.ContextCompat

/**
 * Position fixes for the parent's live map.
 *
 * It uses the platform [LocationManager], so it works on every phone without Play
 * Services. Only the best fix of the two low-power providers is kept; nothing is
 * recorded on this device — the newest point goes to the family server and no more.
 */
class LocationTracker(context: Context) {

    private val appContext = context.applicationContext
    private val manager: LocationManager? =
        appContext.getSystemService(LocationManager::class.java)

    @Volatile
    private var latest: Location? = null

    private val listener = object : LocationListener {
        override fun onLocationChanged(location: Location) {
            if (location.accuracy > 0) accept(location)
        }

        override fun onProviderEnabled(provider: String) {}

        override fun onProviderDisabled(provider: String) {}

        @Deprecated("Used by Android 8 to 10 only")
        override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}
    }

    private fun accept(location: Location) {
        val current = latest
        if (current == null || location.time >= current.time) latest = location
    }

    fun hasPermission(): Boolean {
        val fine = ContextCompat.checkSelfPermission(appContext, Manifest.permission.ACCESS_FINE_LOCATION)
        val coarse = ContextCompat.checkSelfPermission(appContext, Manifest.permission.ACCESS_COARSE_LOCATION)
        return fine == PackageManager.PERMISSION_GRANTED || coarse == PackageManager.PERMISSION_GRANTED
    }

    /** Start listening, or return false when the phone has not allowed location. */
    fun start(): Boolean {
        val service = manager ?: return false
        if (!hasPermission()) return false
        var started = false
        for (provider in PROVIDERS) {
            try {
                if (!service.isProviderEnabled(provider)) continue
                service.getLastKnownLocation(provider)?.let { accept(it) }
                service.requestLocationUpdates(provider, INTERVAL_MS, MIN_DISTANCE_M, listener, Looper.getMainLooper())
                started = true
            } catch (_: SecurityException) {
                // Permission was withdrawn between the check and the call.
            } catch (_: IllegalArgumentException) {
                // The provider is not usable on this phone.
            }
        }
        return started
    }

    fun stop() {
        try {
            manager?.removeUpdates(listener)
        } catch (_: Throwable) {
            // Already unregistered.
        }
    }

    /** The newest fix, or null while the phone has none yet. */
    fun best(): Location? {
        val service = manager ?: return latest
        if (!hasPermission()) return latest
        for (provider in PROVIDERS) {
            val known = try {
                service.getLastKnownLocation(provider)
            } catch (_: Throwable) {
                null
            }
            if (known != null && known.accuracy > 0) accept(known)
        }
        return latest
    }

    companion object {
        private val PROVIDERS = listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER)
        private const val INTERVAL_MS = 15_000L
        private const val MIN_DISTANCE_M = 20f
    }
}
