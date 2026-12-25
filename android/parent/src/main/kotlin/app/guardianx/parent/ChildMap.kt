package app.guardianx.parent

import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.ln
import kotlin.math.roundToInt
import kotlin.math.tan

/**
 * A small OpenStreetMap tile map that shows one child device's newest real position.
 *
 * It loads standard OSM tiles (attribution shown on the map), draws a marker for the
 * device and a circle for the reported accuracy. Drag moves the map; the centre button
 * puts the child back in the middle. No map is drawn without a reported position.
 */
@Composable
fun ChildMap(
    lat: Double,
    lon: Double,
    accuracyM: Double?,
    modifier: Modifier = Modifier,
) {
    var zoom by remember { mutableStateOf(16) }
    // Screen offset of the marker from the middle of the map; (0,0) follows the child.
    var pan by remember { mutableStateOf(Offset.Zero) }
    var size by remember { mutableStateOf(IntSize.Zero) }
    var tick by remember { mutableStateOf(0) }

    Box(modifier.background(Color(0xFFE8EEF2))) {
        Canvas(
            Modifier
                .fillMaxSize()
                .onSizeChanged { size = it }
                .pointerInput(zoom) {
                    detectDragGestures { change, dragAmount ->
                        change.consume()
                        pan += dragAmount
                    }
                },
        ) {
            // Read the tick so a tile that just finished loading redraws the map.
            @Suppress("UNUSED_VARIABLE") val redraw = tick
            if (size.width <= 0 || size.height <= 0) return@Canvas
            val scale = 256.0 * (1 shl zoom)
            val childX = lonToWorldX(lon, scale)
            val childY = latToWorldY(lat, scale)
            val widthHalf = size.width / 2.0
            val heightHalf = size.height / 2.0
            val originX = -childX + widthHalf + pan.x
            val originY = -childY + heightHalf + pan.y
            val maxTile = (1 shl zoom) - 1

            val txFrom = floor((childX - widthHalf - pan.x) / 256.0).toInt().coerceIn(0, maxTile)
            val txTo = floor((childX + widthHalf - pan.x) / 256.0).toInt().coerceIn(0, maxTile)
            val tyFrom = floor((childY - heightHalf - pan.y) / 256.0).toInt().coerceIn(0, maxTile)
            val tyTo = floor((childY + heightHalf - pan.y) / 256.0).toInt().coerceIn(0, maxTile)

            for (tx in txFrom..txTo) {
                for (ty in tyFrom..tyTo) {
                    val key = "$zoom/$tx/$ty"
                    val left = (tx * 256.0 + originX).roundToInt()
                    val top = (ty * 256.0 + originY).roundToInt()
                    val image = TileSource.cached(key)
                    if (image != null) {
                        drawImage(
                            image = image,
                            srcOffset = IntOffset.Zero,
                            srcSize = IntSize(image.width, image.height),
                            dstOffset = IntOffset(left, top),
                            dstSize = IntSize(257, 257),
                        )
                    } else {
                        TileSource.load(key, zoom, tx, ty) { tick++ }
                    }
                }
            }

            val markerX = widthHalf.toFloat() + pan.x
            val markerY = heightHalf.toFloat() + pan.y
            val metersPerPixel = 156543.03392 * cos(Math.toRadians(lat)) / (1 shl zoom)
            if (accuracyM != null && accuracyM > 0 && metersPerPixel > 0) {
                val radius = (accuracyM / metersPerPixel).toFloat().coerceIn(4f, 600f)
                drawCircle(
                    color = Color(0x332196F3),
                    radius = radius,
                    center = Offset(markerX, markerY),
                )
            }
            drawCircle(color = Color.White, radius = 12.dp.toPx(), center = Offset(markerX, markerY))
            drawCircle(color = Color(0xFF1565C0), radius = 8.dp.toPx(), center = Offset(markerX, markerY))
        }

        // Map controls: zoom in, zoom out, centre on the child.
        TextButton(
            onClick = { zoom = (zoom + 1).coerceAtMost(19) },
            modifier = Modifier.align(Alignment.TopEnd).padding(4.dp),
        ) { Text("+", fontWeight = FontWeight.Bold, fontSize = 20.sp, color = Color(0xFF0D47A1)) }
        TextButton(
            onClick = { zoom = (zoom - 1).coerceAtLeast(3) },
            modifier = Modifier.align(Alignment.CenterEnd).padding(4.dp),
        ) { Text("−", fontWeight = FontWeight.Bold, fontSize = 20.sp, color = Color(0xFF0D47A1)) }
        if (pan != Offset.Zero) {
            TextButton(
                onClick = { pan = Offset.Zero },
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(4.dp)
                    .background(Color(0xCCFFFFFF), RoundedCornerShape(6.dp)),
            ) { Text("Centre on child", fontSize = 12.sp, color = Color(0xFF0D47A1)) }
        }
        Text(
            "© OpenStreetMap contributors",
            modifier = Modifier
                .align(Alignment.BottomStart)
                .background(Color(0xCCFFFFFF))
                .padding(horizontal = 4.dp, vertical = 2.dp),
            fontSize = 10.sp,
            color = Color(0xFF37474F),
        )
    }
}

/** Web Mercator: longitude to world pixel at the given world width. */
private fun lonToWorldX(lon: Double, scale: Double): Double = (lon + 180.0) / 360.0 * scale

/** Web Mercator: latitude to world pixel at the given world height. */
private fun latToWorldY(lat: Double, scale: Double): Double {
    val clamped = lat.coerceIn(-85.05112878, 85.05112878)
    val rad = Math.toRadians(clamped)
    val y = ln(tan(rad) + 1.0 / cos(rad))
    return (1.0 - y / PI) / 2.0 * scale
}

/** Tile downloader with a small in-memory cache; failures are retried after 30 s. */
private object TileSource {
    private val http: OkHttpClient = OkHttpClient.Builder().build()
    private val cache = ConcurrentHashMap<String, ImageBitmap>()
    private val failedAt = ConcurrentHashMap<String, Long>()
    private val loading = ConcurrentHashMap.newKeySet<String>()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val main = Handler(Looper.getMainLooper())

    fun cached(key: String): ImageBitmap? = cache[key]

    fun load(key: String, zoom: Int, x: Int, y: Int, onLoaded: () -> Unit) {
        if (cache.containsKey(key) || key in loading) return
        val failed = failedAt[key]
        if (failed != null && System.currentTimeMillis() - failed < 30_000) return
        if (!loading.add(key)) return
        scope.launch {
            try {
                val request = Request.Builder()
                    .url("https://tile.openstreetmap.org/$zoom/$x/$y.png")
                    .header("User-Agent", "GuardianX-Parent/1.0 (Android; family safety app)")
                    .build()
                http.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) {
                        failedAt[key] = System.currentTimeMillis()
                        return@use
                    }
                    val bytes = response.body?.bytes()
                    val bitmap = bytes?.let { BitmapFactory.decodeByteArray(it, 0, it.size) }
                    if (bitmap != null) {
                        if (cache.size > 240) cache.clear()
                        cache[key] = bitmap.asImageBitmap()
                        failedAt.remove(key)
                        main.post { onLoaded() }
                    } else {
                        failedAt[key] = System.currentTimeMillis()
                    }
                }
            } catch (_: Throwable) {
                failedAt[key] = System.currentTimeMillis()
            } finally {
                loading.remove(key)
            }
        }
    }
}
