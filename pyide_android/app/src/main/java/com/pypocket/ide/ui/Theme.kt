package com.pypocket.ide.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

/** One dark palette shared by the editor, highlighter and console. */
object IdeColors {
    val background = Color(0xFF1E1E2E)
    val surface = Color(0xFF181825)
    val surfaceHigh = Color(0xFF313244)
    val gutter = Color(0xFF181825)
    val gutterText = Color(0xFF6C7086)
    val text = Color(0xFFCDD6F4)
    val dim = Color(0xFF7F849C)
    val cursor = Color(0xFFF5E0DC)
    val accent = Color(0xFF89B4FA)
    val run = Color(0xFFA6E3A1)
    val stop = Color(0xFFF38BA8)
    val error = Color(0xFFF38BA8)

    // Syntax
    val keyword = Color(0xFFCBA6F7)
    val string = Color(0xFFA6E3A1)
    val comment = Color(0xFF6C7086)
    val number = Color(0xFFFAB387)
    val constant = Color(0xFFFAB387)
    val function = Color(0xFF89B4FA)
    val className = Color(0xFFF9E2AF)
    val builtin = Color(0xFF89DCEB)
    val decorator = Color(0xFFF5C2E7)
    val self = Color(0xFFF38BA8)
}

private val scheme = darkColorScheme(
    primary = IdeColors.accent,
    onPrimary = Color(0xFF11111B),
    secondary = IdeColors.keyword,
    background = IdeColors.background,
    onBackground = IdeColors.text,
    surface = IdeColors.surface,
    onSurface = IdeColors.text,
    surfaceVariant = IdeColors.surfaceHigh,
    onSurfaceVariant = IdeColors.text,
    surfaceContainer = IdeColors.surface,
    surfaceContainerHigh = IdeColors.surfaceHigh,
    error = IdeColors.error,
)

@Composable
fun PyPocketTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = scheme, content = content)
}
