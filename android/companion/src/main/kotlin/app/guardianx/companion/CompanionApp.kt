package app.guardianx.companion

import android.app.Application

class CompanionApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Notifications.ensureChannels(this)
    }
}
