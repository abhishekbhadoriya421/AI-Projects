package com.pypocket.ide.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.PlatformTextStyle
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.LineHeightStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * Code editor: line-number gutter + syntax-highlighted text field.
 *
 * Lines never soft-wrap (the field sits in a horizontal scroller with unbounded
 * width), which keeps every gutter number aligned with its line and preserves
 * Python's indentation visually. The gutter and the field share one TextStyle,
 * so their line heights are identical.
 */
@Composable
fun CodeEditor(
    value: TextFieldValue,
    onValueChange: (TextFieldValue) -> Unit,
    fontSize: Float,
    errorLine: Int?,
    modifier: Modifier = Modifier,
    highlight: Boolean = true,
    marks: List<Mark> = emptyList(),
    breakpoints: Set<Int> = emptySet(),
    debugLine: Int? = null,
    problemLines: Map<Int, Boolean> = emptyMap(), // line -> isError
    onGutterTap: (Int) -> Unit = {},
    onShortcut: (KeyEvent) -> Boolean = { false },
) {
    val style = remember(fontSize) {
        TextStyle(
            fontFamily = FontFamily.Monospace,
            fontSize = fontSize.sp,
            lineHeight = (fontSize * 1.45f).sp,
            color = IdeColors.text,
            platformStyle = PlatformTextStyle(includeFontPadding = false),
            lineHeightStyle = LineHeightStyle(
                alignment = LineHeightStyle.Alignment.Center,
                trim = LineHeightStyle.Trim.None,
            ),
        )
    }
    val lineCount = remember(value.text) { value.text.count { it == '\n' } + 1 }
    val gutterText = remember(lineCount, errorLine, breakpoints, debugLine, problemLines) {
        buildAnnotatedString {
            for (i in 1..lineCount) {
                when {
                    i == debugLine -> withStyle(SpanStyle(color = IdeColors.className, fontWeight = FontWeight.Bold)) {
                        append(if (i in breakpoints) "●➜$i" else "➜ $i")
                    }
                    i in breakpoints -> withStyle(SpanStyle(color = IdeColors.error, fontWeight = FontWeight.Bold)) {
                        append("● $i")
                    }
                    i == errorLine -> withStyle(SpanStyle(color = IdeColors.error, fontWeight = FontWeight.Bold)) {
                        append("✗ $i")
                    }
                    problemLines[i] == true -> withStyle(SpanStyle(color = IdeColors.error)) { append(i.toString()) }
                    problemLines[i] == false -> withStyle(SpanStyle(color = IdeColors.className)) { append(i.toString()) }
                    else -> append(i.toString())
                }
                if (i < lineCount) append('\n')
            }
        }
    }
    val transformation = remember(highlight, marks) {
        if (highlight || marks.isNotEmpty()) PythonVisualTransformation(marks, python = highlight)
        else VisualTransformation.None
    }
    var gutterLayout by remember { mutableStateOf<TextLayoutResult?>(null) }
    val vScroll = rememberScrollState()
    val hScroll = rememberScrollState()

    BoxWithConstraints(modifier.fillMaxSize().background(IdeColors.background)) {
        val viewportHeight = maxHeight
        Row(
            Modifier
                .verticalScroll(vScroll)
                .heightIn(min = viewportHeight)
        ) {
            Text(
                text = gutterText,
                style = style.copy(color = IdeColors.gutterText, textAlign = TextAlign.End),
                softWrap = false,
                onTextLayout = { gutterLayout = it },
                modifier = Modifier
                    .background(IdeColors.gutter)
                    .heightIn(min = viewportHeight)
                    .widthIn(min = 40.dp)
                    .padding(start = 6.dp, end = 8.dp, top = 8.dp, bottom = 8.dp)
                    // Tap a line number to add/remove a breakpoint (like VS Code's red dot).
                    .pointerInput(lineCount) {
                        detectTapGestures { pos ->
                            val layout = gutterLayout ?: return@detectTapGestures
                            if (pos.y <= layout.size.height) {
                                onGutterTap(layout.getLineForVerticalPosition(pos.y) + 1)
                            }
                        }
                    },
            )
            BoxWithConstraints(Modifier.weight(1f)) {
                val minWidth = maxWidth
                Box(Modifier.horizontalScroll(hScroll)) {
                    BasicTextField(
                        value = value,
                        onValueChange = onValueChange,
                        textStyle = style,
                        cursorBrush = SolidColor(IdeColors.cursor),
                        visualTransformation = transformation,
                        keyboardOptions = KeyboardOptions(
                            capitalization = KeyboardCapitalization.None,
                            autoCorrectEnabled = false,
                            keyboardType = KeyboardType.Ascii,
                        ),
                        modifier = Modifier
                            .onPreviewKeyEvent { onShortcut(it) }
                            .widthIn(min = minWidth)
                            .heightIn(min = viewportHeight)
                            .padding(start = 8.dp, end = 48.dp, top = 8.dp, bottom = 8.dp),
                    )
                }
            }
        }
    }
}
