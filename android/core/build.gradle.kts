plugins {
    id("com.android.library")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.serialization")
}

// Both apps ship pointed at the server that built them, so a real phone reaches it on
// its first run instead of having to retype an address. Override the host in
// gradle.properties (`guardianx.serverHost`) or with -Pguardianx.serverHost=1.2.3.4.
val serverHost: String = (project.findProperty("guardianx.serverHost") as? String)
    ?.trim()
    ?.takeIf { it.isNotEmpty() }
    ?: "10.0.2.2"

android {
    namespace = "app.guardianx.core"
    compileSdk = 34

    defaultConfig {
        minSdk = 26
        consumerProguardFiles("consumer-rules.pro")
        buildConfigField("String", "DEFAULT_SERVER", "\"http://$serverHost:8000\"")
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    api("androidx.core:core-ktx:1.13.1")
    api("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    api("org.jetbrains.kotlinx:kotlinx-serialization-json:1.6.3")
    api("com.squareup.okhttp3:okhttp:4.12.0")

    // WebRTC (Unified Plan). Swap the artifact if you prefer another fork; the
    // public API used here is the standard org.webrtc one.
    api("io.github.webrtc-sdk:android:125.6422.07")

    // CameraX drives the on-device camera; frames are handed to WebRTC as I420.
    api("androidx.camera:camera-core:1.3.4")
    api("androidx.camera:camera-camera2:1.3.4")
    api("androidx.camera:camera-lifecycle:1.3.4")
    api("androidx.lifecycle:lifecycle-common:2.8.4")
}
