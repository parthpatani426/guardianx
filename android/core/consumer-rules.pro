# WebRTC and kotlinx.serialization both rely on reflection/JNI; keep their members.
-keep class org.webrtc.** { *; }
-keepclassmembers class kotlinx.serialization.json.** { *; }
-keepattributes *Annotation*, InnerClasses
