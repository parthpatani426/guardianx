package app.guardianx.core.capture

import android.content.Context
import android.util.Log
import android.util.Size
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleOwner
import org.webrtc.CapturerObserver
import org.webrtc.JavaI420Buffer
import org.webrtc.SurfaceTextureHelper
import org.webrtc.VideoCapturer
import org.webrtc.VideoFrame
import java.nio.ByteBuffer
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * CameraX-backed [VideoCapturer].
 *
 * WebRTC's own camera capturer bypasses CameraX, so this adapter binds an
 * `ImageAnalysis` use case, converts each YUV_420_888 frame to I420 and hands it to
 * WebRTC's [CapturerObserver]. CameraX gives us the standard camera permission and
 * lifecycle behaviour, including automatic release when the foreground service stops.
 */
class CameraXVideoCapturer(
    private val context: Context,
    private val lifecycleOwner: LifecycleOwner,
    private val lensFacing: Int,
) : VideoCapturer {

    private val mainExecutor = ContextCompat.getMainExecutor(context)
    private val analysisExecutor: ExecutorService = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "gx-camera")
    }

    @Volatile
    private var observer: CapturerObserver? = null

    @Volatile
    private var provider: ProcessCameraProvider? = null

    @Volatile
    private var analysis: ImageAnalysis? = null

    @Volatile
    private var running = false

    override fun initialize(
        surfaceTextureHelper: SurfaceTextureHelper?,
        applicationContext: Context?,
        capturerObserver: CapturerObserver?,
    ) {
        observer = capturerObserver
    }

    override fun isScreencast(): Boolean = false

    override fun startCapture(width: Int, height: Int, framerate: Int) {
        if (running) return
        running = true
        val future = ProcessCameraProvider.getInstance(context)
        future.addListener({
            if (!running) return@addListener
            try {
                val cameraProvider = future.get()
                provider = cameraProvider
                val selector = if (lensFacing == CameraSelector.LENS_FACING_FRONT) {
                    CameraSelector.DEFAULT_FRONT_CAMERA
                } else {
                    CameraSelector.DEFAULT_BACK_CAMERA
                }
                val imageAnalysis = ImageAnalysis.Builder()
                    .setTargetResolution(Size(width, height))
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_YUV_420_888)
                    .build()
                imageAnalysis.setAnalyzer(analysisExecutor) { image -> publish(image) }
                analysis = imageAnalysis
                cameraProvider.unbindAll()
                cameraProvider.bindToLifecycle(lifecycleOwner, selector, imageAnalysis)
                observer?.onCapturerStarted(true)
            } catch (error: Exception) {
                Log.e(TAG, "Camera could not start", error)
                running = false
                observer?.onCapturerStarted(false)
            }
        }, mainExecutor)
    }

    override fun changeCaptureFormat(width: Int, height: Int, framerate: Int) = Unit

    override fun stopCapture() {
        if (!running) {
            observer?.onCapturerStopped()
            return
        }
        running = false
        runCatching { analysis?.clearAnalyzer() }
        analysis = null
        mainExecutor.execute {
            runCatching { provider?.unbindAll() }
            provider = null
            observer?.onCapturerStopped()
        }
    }

    override fun dispose() {
        running = false
        runCatching { analysis?.clearAnalyzer() }
        analysis = null
        analysisExecutor.shutdown()
    }

    private fun publish(image: ImageProxy) {
        val target = observer
        if (target == null) {
            image.close()
            return
        }
        var buffer: JavaI420Buffer? = null
        var frame: VideoFrame? = null
        try {
            val width = image.width
            val height = image.height
            if (width <= 0 || height <= 0) return
            val i420 = JavaI420Buffer.allocate(width, height)
            buffer = i420
            copyPlane(image.planes[0], i420.dataY, i420.strideY, width, height)
            copyPlane(image.planes[1], i420.dataU, i420.strideU, width / 2, height / 2)
            copyPlane(image.planes[2], i420.dataV, i420.strideV, width / 2, height / 2)
            val videoFrame = VideoFrame(i420, image.imageInfo.rotationDegrees, image.imageInfo.timestamp)
            frame = videoFrame
            target.onFrameCaptured(videoFrame)
        } catch (error: Throwable) {
            Log.w(TAG, "Dropped a camera frame", error)
        } finally {
            frame?.release()
            buffer?.release()
            image.close()
        }
    }

    /** Stride-aware plane copy: CameraX rows are padded, I420 rows are tight. */
    private fun copyPlane(
        plane: ImageProxy.PlaneProxy,
        destination: ByteBuffer,
        destinationStride: Int,
        width: Int,
        height: Int,
    ) {
        val source = plane.buffer
        val rowStride = plane.rowStride
        val pixelStride = plane.pixelStride
        val row = ByteArray(maxOf(rowStride, width))
        for (y in 0 until height) {
            val available = minOf(rowStride, source.remaining())
            if (available <= 0) break
            source.get(row, 0, available)
            val offset = y * destinationStride
            if (offset + width > destination.capacity()) break
            destination.position(offset)
            if (pixelStride <= 1) {
                destination.put(row, 0, minOf(width, available))
            } else {
                for (x in 0 until width) {
                    val index = x * pixelStride
                    if (index >= available) break
                    destination.put(row[index])
                }
            }
        }
    }

    companion object {
        private const val TAG = "GuardianXCamera"
    }
}
