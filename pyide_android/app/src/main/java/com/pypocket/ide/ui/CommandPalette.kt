package com.pypocket.ide.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.HorizontalDivider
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
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.pypocket.ide.CodeSymbol

/** One entry of the command palette. */
class PaletteCommand(val label: String, val shortcut: String = "", val action: () -> Unit)

private sealed class Row2 {
    class Cmd(val c: PaletteCommand) : Row2()
    class FileRow(val path: String) : Row2()
    class Sym(val s: CodeSymbol) : Row2()
    class Hint(val text: String, val action: (() -> Unit)?) : Row2()
}

/** VS Code-style fuzzy match: every typed character appears in order. */
private fun fuzzy(text: String, query: String): Boolean {
    if (query.isEmpty()) return true
    var i = 0
    val t = text.lowercase()
    for (ch in query.lowercase()) {
        i = t.indexOf(ch, i)
        if (i < 0) return false
        i++
    }
    return true
}

/**
 * Command palette:
 *   (nothing)  quick-open files         ">"  commands
 *   "@"        symbols in this file     ":"  go to line
 *   "%"        search text in all files
 */
@Composable
fun CommandPalette(
    initial: String,
    files: List<String>,
    commands: List<PaletteCommand>,
    loadSymbols: suspend () -> List<CodeSymbol>,
    onOpenFile: (String) -> Unit,
    onSymbol: (CodeSymbol) -> Unit,
    onLine: (Int) -> Unit,
    onSearch: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var input by remember { mutableStateOf(TextFieldValue(initial, TextRange(initial.length))) }
    var symbols by remember { mutableStateOf<List<CodeSymbol>?>(null) }
    val focus = remember { FocusRequester() }
    val q = input.text
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }
    LaunchedEffect(q.startsWith("@")) { if (q.startsWith("@") && symbols == null) symbols = loadSymbols() }

    fun done(action: () -> Unit) {
        onDismiss()
        action()
    }

    val rows: List<Row2> = when {
        q.startsWith(">") -> {
            val t = q.drop(1).trim()
            commands.filter { fuzzy(it.label, t) }.map<PaletteCommand, Row2> { Row2.Cmd(it) }
        }
        q.startsWith("@") -> {
            val t = q.drop(1).trim()
            val s = symbols
            val found: List<Row2> = s?.filter { fuzzy(it.name, t) }?.map<CodeSymbol, Row2> { Row2.Sym(it) } ?: emptyList()
            when {
                s == null -> listOf<Row2>(Row2.Hint("Loading symbols…", null))
                found.isEmpty() -> listOf<Row2>(Row2.Hint("No symbols", null))
                else -> found
            }
        }
        q.startsWith(":") -> {
            val n = q.drop(1).trim().toIntOrNull()
            listOf<Row2>(
                if (n != null) Row2.Hint("Go to line $n", { done { onLine(n) } })
                else Row2.Hint("Type a line number", null),
            )
        }
        q.startsWith("%") -> {
            val t = q.drop(1).trim()
            listOf<Row2>(
                if (t.isNotEmpty()) Row2.Hint("Search all files for \"$t\"", { done { onSearch(t) } })
                else Row2.Hint("Type text to search in every file", null),
            )
        }
        else -> {
            val hint = Row2.Hint("> commands   @ symbols   : go to line   % search in files", null)
            listOf<Row2>(hint) + files.filter { fuzzy(it, q) }
                .sortedBy { if (it.substringAfterLast('/').startsWith(q, ignoreCase = true)) 0 else 1 }
                .take(200).map<String, Row2> { Row2.FileRow(it) }
        }
    }

    fun runFirst() {
        when (val r = rows.firstOrNull { it !is Row2.Hint || it.action != null }) {
            is Row2.Cmd -> done(r.c.action)
            is Row2.FileRow -> done { onOpenFile(r.path) }
            is Row2.Sym -> done { onSymbol(r.s) }
            is Row2.Hint -> r.action?.invoke()
            null -> Unit
        }
    }

    Dialog(onDismissRequest = onDismiss, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Box(
            Modifier
                .fillMaxSize()
                .clickable(onClick = onDismiss),
            contentAlignment = Alignment.TopCenter,
        ) {
            Column(
                Modifier
                    .statusBarsPadding()
                    .padding(top = 8.dp, start = 10.dp, end = 10.dp)
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(IdeColors.surface)
                    .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null) {},
            ) {
                BasicTextField(
                    value = input,
                    onValueChange = { input = it },
                    singleLine = true,
                    textStyle = TextStyle(color = IdeColors.text, fontSize = 16.sp, fontFamily = FontFamily.Monospace),
                    cursorBrush = SolidColor(IdeColors.cursor),
                    keyboardOptions = KeyboardOptions(
                        capitalization = KeyboardCapitalization.None,
                        autoCorrectEnabled = false,
                        imeAction = ImeAction.Go,
                    ),
                    keyboardActions = KeyboardActions(onGo = { runFirst() }, onDone = { runFirst() }),
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(10.dp)
                        .clip(RoundedCornerShape(6.dp))
                        .background(IdeColors.background)
                        .padding(10.dp)
                        .focusRequester(focus),
                )
                HorizontalDivider(color = IdeColors.surfaceHigh)
                LazyColumn(Modifier.heightIn(max = 460.dp)) {
                    items(rows) { r ->
                        when (r) {
                            is Row2.Cmd -> PaletteRow(r.c.label, r.c.shortcut) { done(r.c.action) }
                            is Row2.FileRow -> PaletteRow(
                                r.path.substringAfterLast('/'),
                                r.path.substringBeforeLast('/', ""),
                            ) { done { onOpenFile(r.path) } }
                            is Row2.Sym -> PaletteRow(
                                "  ".repeat(r.s.depth) + symbolIcon(r.s.type) + " " + r.s.name,
                                "Ln ${r.s.line}",
                            ) { done { onSymbol(r.s) } }
                            is Row2.Hint -> PaletteRow(r.text, "", dim = r.action == null) { r.action?.invoke() }
                        }
                    }
                }
            }
        }
    }
}

private fun symbolIcon(type: String) = when (type) {
    "class" -> "◆"
    "function" -> "ƒ"
    else -> "▪"
}

@Composable
private fun PaletteRow(label: String, detail: String, dim: Boolean = false, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(horizontal = 14.dp, vertical = 11.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label, color = if (dim) IdeColors.dim else IdeColors.text, fontSize = 15.sp,
            maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f),
        )
        if (detail.isNotEmpty()) {
            Text(
                detail, color = IdeColors.dim, fontSize = 12.sp, maxLines = 1,
                fontFamily = FontFamily.Monospace, modifier = Modifier.padding(start = 8.dp),
            )
        }
    }
}

/** Unused color kept for previews. */
@Suppress("unused")
private val paletteScrim = Color(0x99000000)
