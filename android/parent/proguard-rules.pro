# WebRTC is JNI + reflection; do not shrink it.
-keep class org.webrtc.** { *; }
-keepclassmembers class app.guardianx.core.** { *; }
