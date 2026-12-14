package com.pypocket.ide.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pypocket.ide.Completion
import com.pypocket.ide.Suggestion

/** (label shown on the key, action passed to the ViewModel) */
private val SYMBOL_KEYS = listOf(
    "⚡" to "ACTIONS", "ⓘ" to "DOCS", "⇥" to "TAB", ":" to ":", "(" to "(", ")" to ")", "[" to "[", "]" to "]",
    "{" to "{", "}" to "}", "=" to "=", "\"" to "\"", "'" to "'", "#" to "#", "_" to "_",
    "←" to "LEFT", "→" to "RIGHT", "⇤" to "DEDENT",
    "." to ".", "," to ",", "+" to "+", "-" to "-", "*" to "*", "/" to "/",
    "<" to "<", ">" to ">", "!" to "!", "%" to "%",
)

/**
 * Quick-symbol row that sits right above the soft keyboard. Keys are plain
 * clickables (not focusable), so tapping them never closes the keyboard.
 */
@Composable
fun SymbolBar(onKey: (String) -> Unit, modifier: Modifier = Modifier) {
    Row(
        modifier
            .fillMaxWidth()
            .background(IdeColors.surface)
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = 4.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        for ((label, action) in SYMBOL_KEYS) {
            val special = action.length > 1
            Box(
                Modifier
                    .widthIn(min = if (special) 46.dp else 38.dp)
                    .height(40.dp)
                    .clip(RoundedCornerShape(8.dp))
                    .background(if (special) Color(0xFF45475A) else IdeColors.surfaceHigh)
                    .clickable { onKey(action) },
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    label,
                    color = if (special) IdeColors.accent else IdeColors.text,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 17.sp,
                    fontWeight = FontWeight.Medium,
                )
            }
        }
    }
}

private fun typeColor(type: String): Color = when (type) {
    "function" -> IdeColors.function
    "class" -> IdeColors.className
    "module" -> IdeColors.keyword
    "keyword" -> IdeColors.keyword
    "param" -> IdeColors.number
    "instance", "statement" -> IdeColors.builtin
    "snippet" -> IdeColors.decorator
    else -> IdeColors.text
}

private fun typeBadge(type: String): String = when (type) {
    "function" -> "ƒ"
    "class" -> "C"
    "module" -> "M"
    "keyword" -> "k"
    "param" -> "="
    "instance", "statement" -> "v"
    "path" -> "/"
    "snippet" -> "⌘"
    else -> "·"
}

/**
 * Code suggestions strip (above the symbol bar): the call signature of the
 * function being called, then tappable completions from jedi.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun SuggestionBar(
    completion: Completion,
    onPick: (Suggestion) -> Unit,
    modifier: Modifier = Modifier,
    onLongPress: (Suggestion) -> Unit = {},
) {
    if (completion.items.isEmpty() && completion.signature == null) return
    val scroll = rememberScrollState()
    LaunchedEffect(completion) { scroll.scrollTo(0) }
    Column(modifier.fillMaxWidth().background(Color(0xFF11111B))) {
        completion.signature?.let { sig ->
            Text(
                text = highlightSignature(sig, completion.paramIndex),
                fontFamily = FontFamily.Monospace,
                fontSize = 12.sp,
                color = IdeColors.dim,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
            )
        }
        if (completion.items.isNotEmpty()) {
            Row(
                Modifier
                    .horizontalScroll(scroll)
                    .padding(horizontal = 4.dp, vertical = 3.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                for (item in completion.items) {
                    Row(
                        Modifier
                            .height(34.dp)
                            .clip(RoundedCornerShape(17.dp))
                            .background(IdeColors.surfaceHigh)
                            .combinedClickable(onClick = { onPick(item) }, onLongClick = { onLongPress(item) })
                            .padding(horizontal = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            typeBadge(item.type),
                            color = typeColor(item.type),
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            modifier = Modifier.size(width = 14.dp, height = 16.dp),
                        )
                        Text(
                            item.name,
                            color = IdeColors.text,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 14.sp,
                        )
                        if (item.detail.isNotEmpty()) {
                            Text(
                                "  " + item.detail,
                                color = IdeColors.dim,
                                fontSize = 11.sp,
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
        }
    }
}

/** Bold the parameter the cursor is currently on, e.g. print(*values, **sep=" "**, ...). */
private fun highlightSignature(sig: String, paramIndex: Int) = buildAnnotatedString {
    val open = sig.indexOf('(')
    val close = sig.lastIndexOf(')')
    if (paramIndex < 0 || open < 0 || close <= open) {
        append(sig)
        return@buildAnnotatedString
    }
    // Split the parameter list on top-level commas only.
    val params = mutableListOf<IntRange>()
    var depth = 0
    var start = open + 1
    for (i in open + 1 until close) {
        when (sig[i]) {
            '(', '[', '{' -> depth++
            ')', ']', '}' -> depth--
            ',' -> if (depth == 0) {
                params.add(start until i); start = i + 1
            }
        }
    }
    params.add(start until close)
    val target = params.getOrNull(paramIndex)
    if (target == null) {
        append(sig)
        return@buildAnnotatedString
    }
    append(sig.substring(0, target.first))
    withStyle(SpanStyle(color = IdeColors.accent, fontWeight = FontWeight.Bold)) {
        append(sig.substring(target.first, target.last + 1))
    }
    append(sig.substring(target.last + 1))
}
