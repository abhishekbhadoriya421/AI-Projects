package com.pypocket.ide.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val TERM_KEYS = listOf(
    "^C", "↑", "↓", "⇥", "clear", "/", "-", "~", ".", "|", ">", "*", "\"", "'", "$", "&", "_", "=", ":",
)

/**
 * Terminal tab: scrolling output, a command line with the prompt in front,
 * and a key row (Ctrl+C, history, symbols that are awkward on a phone keyboard).
 */
@Composable
fun TerminalPanel(
    text: AnnotatedString,
    prompt: String,
    busy: Boolean,
    fontSize: Float,
    onSubmit: (String) -> Unit,
    onInterrupt: () -> Unit,
    onClear: () -> Unit,
    historyPrev: () -> String?,
    historyNext: () -> String,
    modifier: Modifier = Modifier,
) {
    var input by remember { mutableStateOf(TextFieldValue("")) }
    val scroll = rememberScrollState()
    val focus = remember { FocusRequester() }
    val size = (fontSize - 1f).coerceAtLeast(10f)

    LaunchedEffect(text) { scroll.scrollTo(scroll.maxValue) }
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }

    fun setInput(s: String) {
        input = TextFieldValue(s, TextRange(s.length))
    }

    fun submit() {
        onSubmit(input.text)
        input = TextFieldValue("")
    }

    Column(modifier.fillMaxSize().background(Color(0xFF11111B))) {
        Box(
            Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(scroll)
                .padding(horizontal = 10.dp, vertical = 8.dp),
        ) {
            SelectionContainer {
                Text(
                    text,
                    color = IdeColors.text,
                    fontFamily = FontFamily.Monospace,
                    fontSize = size.sp,
                    lineHeight = (size * 1.35f).sp,
                    softWrap = true,
                )
            }
        }
        Row(
            Modifier
                .fillMaxWidth()
                .background(Color(0xFF11111B))
                .padding(horizontal = 10.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                if (busy) "» " else prompt,
                color = if (busy) IdeColors.number else IdeColors.run,
                fontFamily = FontFamily.Monospace,
                fontSize = size.sp,
                maxLines = 1,
                modifier = Modifier.widthIn(max = 180.dp),
            )
            BasicTextField(
                value = input,
                onValueChange = { input = it },
                singleLine = true,
                textStyle = TextStyle(color = IdeColors.text, fontFamily = FontFamily.Monospace, fontSize = size.sp),
                cursorBrush = SolidColor(IdeColors.cursor),
                keyboardOptions = KeyboardOptions(
                    capitalization = KeyboardCapitalization.None,
                    autoCorrectEnabled = false,
                    keyboardType = KeyboardType.Ascii,
                    imeAction = ImeAction.Send,
                ),
                keyboardActions = KeyboardActions(onSend = { submit() }, onDone = { submit() }, onGo = { submit() }),
                modifier = Modifier.weight(1f).focusRequester(focus),
            )
            Box(
                Modifier
                    .clip(RoundedCornerShape(8.dp))
                    .background(IdeColors.accent)
                    .clickable { submit() }
                    .padding(horizontal = 12.dp, vertical = 6.dp),
            ) {
                Text("⏎", color = Color(0xFF11111B), fontWeight = FontWeight.Bold)
            }
        }
        Row(
            Modifier
                .fillMaxWidth()
                .background(IdeColors.surface)
                .horizontalScroll(rememberScrollState())
                .padding(4.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            for (k in TERM_KEYS) {
                val special = k.length > 1 || k == "↑" || k == "↓" || k == "⇥"
                Box(
                    Modifier
                        .widthIn(min = 38.dp)
                        .height(38.dp)
                        .clip(RoundedCornerShape(8.dp))
                        .background(
                            when (k) {
                                "^C" -> IdeColors.stop.copy(alpha = 0.35f)
                                else -> if (special) Color(0xFF45475A) else IdeColors.surfaceHigh
                            },
                        )
                        .clickable {
                            when (k) {
                                "^C" -> onInterrupt()
                                "↑" -> historyPrev()?.let { setInput(it) }
                                "↓" -> setInput(historyNext())
                                "clear" -> onClear()
                                else -> {
                                    val ins = if (k == "⇥") "    " else k
                                    val t = input.text
                                    val s = input.selection.start
                                    val e = input.selection.end
                                    input = TextFieldValue(t.substring(0, s) + ins + t.substring(e), TextRange(s + ins.length))
                                }
                            }
                        }
                        .padding(horizontal = 8.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        k,
                        color = if (special) IdeColors.accent else IdeColors.text,
                        fontFamily = FontFamily.Monospace,
                        fontSize = 15.sp,
                    )
                }
            }
        }
    }
}
