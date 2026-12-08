package com.pypocket.ide.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.rememberTransformableState
import androidx.compose.foundation.gestures.transformable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material3.AssistChip
import androidx.compose.material3.AssistChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties

@Composable
fun OutputPanel(
    consoleText: AnnotatedString,
    plots: List<ImageBitmap>,
    running: Boolean,
    errorLine: Int?,
    stdinText: String,
    onStdinChange: (String) -> Unit,
    onGoToLine: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    val scroll = rememberScrollState()
    var showInput by rememberSaveable { mutableStateOf(stdinText.isNotEmpty()) }
    var zoomed by remember { mutableStateOf<ImageBitmap?>(null) }

    // Follow the output while the script is printing.
    LaunchedEffect(consoleText, plots.size) {
        if (running) scroll.scrollTo(scroll.maxValue)
    }

    Column(modifier.fillMaxSize().background(IdeColors.background)) {
        // ---- Program input (stdin) for input() calls ------------------------
        Row(
            Modifier
                .fillMaxWidth()
                .clickable { showInput = !showInput }
                .padding(horizontal = 12.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                if (stdinText.isEmpty()) "Program input (for input())" else "Program input · ${stdinText.lines().size} line(s)",
                color = IdeColors.dim,
                fontSize = 13.sp,
                modifier = Modifier.weight(1f),
            )
            Icon(
                if (showInput) Icons.Filled.ExpandLess else Icons.Filled.ExpandMore,
                contentDescription = "Toggle program input",
                tint = IdeColors.dim,
            )
        }
        if (showInput) {
            OutlinedTextField(
                value = stdinText,
                onValueChange = onStdinChange,
                placeholder = { Text("One line per input() call") },
                textStyle = TextStyle(fontFamily = FontFamily.Monospace, fontSize = 14.sp),
                maxLines = 4,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp),
            )
        }

        if (errorLine != null && !running) {
            AssistChip(
                onClick = { onGoToLine(errorLine) },
                label = { Text("Go to line $errorLine in editor") },
                leadingIcon = { Icon(Icons.Filled.ErrorOutline, null, tint = IdeColors.error) },
                colors = AssistChipDefaults.assistChipColors(labelColor = IdeColors.text),
                modifier = Modifier.padding(horizontal = 12.dp),
            )
        }

        // ---- Console + plots -----------------------------------------------
        Column(
            Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(scroll)
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (consoleText.isEmpty() && plots.isEmpty()) {
                Text(
                    if (running) "Running…" else "Tap ▶ Run to execute your script.\nprint() output, errors and plots appear here.",
                    color = IdeColors.dim,
                    fontSize = 14.sp,
                )
            } else if (consoleText.isNotEmpty()) {
                SelectionContainer {
                    Text(
                        consoleText,
                        color = IdeColors.text,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 13.sp,
                        lineHeight = 18.sp,
                        softWrap = false,
                        modifier = Modifier.horizontalScroll(rememberScrollState()),
                    )
                }
            }
            plots.forEachIndexed { i, bmp ->
                Column {
                    Text("Figure ${i + 1} · tap to zoom", color = IdeColors.dim, fontSize = 12.sp)
                    Spacer(Modifier.height(4.dp))
                    Image(
                        bitmap = bmp,
                        contentDescription = "Plot ${i + 1}",
                        contentScale = ContentScale.FillWidth,
                        modifier = Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(8.dp))
                            .background(Color.White)
                            .clickable { zoomed = bmp },
                    )
                }
            }
        }
    }

    zoomed?.let { bmp -> ZoomDialog(bmp) { zoomed = null } }
}

/** Full-screen plot viewer: pinch to zoom, drag to pan, tap to close. */
@Composable
private fun ZoomDialog(bitmap: ImageBitmap, onDismiss: () -> Unit) {
    Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        var scale by remember { mutableFloatStateOf(1f) }
        var offset by remember { mutableStateOf(Offset.Zero) }
        val state = rememberTransformableState { zoomChange, panChange, _ ->
            scale = (scale * zoomChange).coerceIn(1f, 6f)
            offset += panChange
        }
        Box(
            Modifier
                .fillMaxSize()
                .background(Color(0xEE000000))
                .pointerInput(Unit) { detectTapGestures(onTap = { onDismiss() }) }
                .transformable(state),
            contentAlignment = Alignment.Center,
        ) {
            Image(
                bitmap = bitmap,
                contentDescription = "Zoomed plot",
                contentScale = ContentScale.Fit,
                modifier = Modifier
                    .fillMaxWidth()
                    .background(Color.White)
                    .graphicsLayer(
                        scaleX = scale, scaleY = scale,
                        translationX = offset.x, translationY = offset.y,
                    ),
            )
        }
    }
}
