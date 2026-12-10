package app.guardianx.companion

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

private val GuardianColors = lightColorScheme(
    primary = Color(0xFF0E2269),
    onPrimary = Color.White,
    secondary = Color(0xFFB3123C),
    background = Color(0xFFF7F8FC),
    surface = Color.White,
)

@Composable
fun GuardianXTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = GuardianColors, content = content)
}
