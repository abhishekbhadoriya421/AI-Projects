package com.pypocket.ide.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pypocket.ide.CodeLocation
import com.pypocket.ide.DebugPause
import com.pypocket.ide.Problem
import com.pypocket.ide.StackFrame

// ============================================================================
// Small shared pieces
// ============================================================================
@Composable
fun Chip(label: String, color: Color = IdeColors.surfaceHigh, textColor: Color = IdeColors.text, onClick: () -> Unit) {
    Box(
        Modifier
            .height(34.dp)
            .clip(RoundedCornerShape(8.dp))
            .background(color)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(label, color = textColor, fontSize = 13.sp, fontWeight = FontWeight.Medium, maxLines = 1)
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(
        text, fontSize = 12.sp, fontWeight = FontWeight.Bold, color = IdeColors.dim,
        modifier = Modifier.padding(top = 12.dp, bottom = 4.dp),
    )
}

/** Single-line input used by the find bar, watch box, palette. */
@Composable
fun MiniField(
    value: String,
    onChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    onSubmit: () -> Unit = {},
) {
    Box(
        modifier
            .clip(RoundedCornerShape(6.dp))
            .background(IdeColors.background)
            .padding(horizontal = 8.dp, vertical = 8.dp),
    ) {
        if (value.isEmpty()) Text(placeholder, color = IdeColors.dim, fontSize = 14.sp)
        BasicTextField(
            value = value,
            onValueChange = onChange,
            singleLine = true,
            textStyle = TextStyle(color = IdeColors.text, fontFamily = FontFamily.Monospace, fontSize = 14.sp),
            cursorBrush = SolidColor(IdeColors.cursor),
            keyboardOptions = KeyboardOptions(
                capitalization = KeyboardCapitalization.None,
                autoCorrectEnabled = false,
                imeAction = ImeAction.Search,
            ),
            keyboardActions = KeyboardActions(onSearch = { onSubmit() }, onDone = { onSubmit() }, onGo = { onSubmit() }),
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

// ============================================================================
// Find / replace bar (Ctrl+F / Ctrl+H)
// ============================================================================
@Composable
fun FindBar(
    query: String,
    onQuery: (String) -> Unit,
    replace: String,
    onReplace: (String) -> Unit,
    showReplace: Boolean,
    onToggleReplace: () -> Unit,
    matchCase: Boolean,
    onMatchCase: () -> Unit,
    regex: Boolean,
    onRegex: () -> Unit,
    word: Boolean,
    onWord: () -> Unit,
    position: Int,
    count: Int,
    onNext: () -> Unit,
    onPrev: () -> Unit,
    onReplaceOne: () -> Unit,
    onReplaceAll: () -> Unit,
    onClose: () -> Unit,
) {
    Column(Modifier.fillMaxWidth().background(IdeColors.surface).padding(6.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                if (showReplace) "▾" else "▸", color = IdeColors.dim, fontSize = 16.sp,
                modifier = Modifier.clickable(onClick = onToggleReplace).padding(horizontal = 4.dp),
            )
            MiniField(query, onQuery, "Find", Modifier.weight(1f), onSubmit = onNext)
            Text(
                if (count == 0) "0" else "${if (position >= 0) position + 1 else "?"}/$count",
                color = if (count == 0 && query.isNotEmpty()) IdeColors.error else IdeColors.dim,
                fontSize = 12.sp, modifier = Modifier.padding(horizontal = 4.dp),
            )
            Toggle("Aa", matchCase, onMatchCase)
            Toggle("ab", word, onWord)
            Toggle(".*", regex, onRegex)
            Toggle("↑", false, onPrev)
            Toggle("↓", false, onNext)
            Toggle("✕", false, onClose)
        }
        if (showReplace) {
            Spacer(Modifier.height(4.dp))
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                Spacer(Modifier.width(20.dp))
                MiniField(replace, onReplace, "Replace", Modifier.weight(1f), onSubmit = onReplaceOne)
                Chip("Replace", onClick = onReplaceOne)
                Chip("All", onClick = onReplaceAll)
            }
        }
    }
}

@Composable
private fun Toggle(label: String, on: Boolean, onClick: () -> Unit) {
    Box(
        Modifier
            .clip(RoundedCornerShape(6.dp))
            .background(if (on) IdeColors.accent.copy(alpha = 0.35f) else Color.Transparent)
            .clickable(onClick = onClick)
            .padding(horizontal = 7.dp, vertical = 6.dp),
    ) {
        Text(label, color = if (on) IdeColors.text else IdeColors.dim, fontSize = 14.sp, fontFamily = FontFamily.Monospace)
    }
}

// ============================================================================
// Status bar (bottom of the editor)
// ============================================================================
@Composable
fun StatusBar(
    line: Int,
    col: Int,
    errors: Int,
    warnings: Int,
    language: String,
    extra: String?,
    onProblems: () -> Unit,
    onGoToLine: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .background(Color(0xFF1F3A5F))
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = 8.dp, vertical = 2.dp),
        horizontalArrangement = Arrangement.spacedBy(14.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            "✗ $errors  ⚠ $warnings", fontSize = 12.sp,
            color = if (errors > 0) Color(0xFFFFB4B4) else Color.White,
            modifier = Modifier.clickable(onClick = onProblems),
        )
        extra?.let { Text(it, fontSize = 12.sp, color = Color(0xFFFFE08A)) }
        Text("Ln $line, Col $col", fontSize = 12.sp, color = Color.White, modifier = Modifier.clickable(onClick = onGoToLine))
        Text("Spaces: 4", fontSize = 12.sp, color = Color.White)
        Text(language, fontSize = 12.sp, color = Color.White)
    }
}

// ============================================================================
// Problems tab
// ============================================================================
@Composable
fun ProblemsPanel(
    problems: List<Problem>,
    fileName: String,
    lintEnabled: Boolean,
    onOpen: (Problem) -> Unit,
    onEnableLint: () -> Unit,
) {
    Column(Modifier.fillMaxSize().background(IdeColors.background)) {
        val errors = problems.count { it.isError }
        Text(
            "$fileName · ${errors} error(s), ${problems.size - errors} warning(s)",
            color = IdeColors.dim, fontSize = 13.sp, modifier = Modifier.padding(12.dp),
        )
        if (!lintEnabled) {
            Column(Modifier.padding(12.dp)) {
                Text("Live problem checking is off.", color = IdeColors.text)
                Spacer(Modifier.height(8.dp))
                OutlinedButton(onClick = onEnableLint) { Text("Turn it on") }
            }
            return@Column
        }
        if (problems.isEmpty()) {
            Text(
                "No problems found ✓\nSyntax errors, undefined names, unused imports and variables show up here as you type.",
                color = IdeColors.dim, fontSize = 14.sp, modifier = Modifier.padding(12.dp),
            )
        }
        LazyColumn(Modifier.fillMaxSize()) {
            items(problems) { p ->
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clickable { onOpen(p) }
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    Text(
                        if (p.isError) "✗" else "⚠",
                        color = if (p.isError) IdeColors.error else IdeColors.className,
                        fontWeight = FontWeight.Bold, modifier = Modifier.width(22.dp),
                    )
                    Column(Modifier.weight(1f)) {
                        Text(p.message, color = IdeColors.text, fontSize = 14.sp)
                        Text("Ln ${p.line}, Col ${p.col + 1} · ${p.code}", color = IdeColors.dim, fontSize = 12.sp)
                    }
                }
                HorizontalDivider(color = IdeColors.surfaceHigh)
            }
        }
    }
}

// ============================================================================
// Debug: toolbar (in the editor) + Run and Debug tab
// ============================================================================
@Composable
fun DebugToolbar(
    pausedAt: String?,
    onContinue: () -> Unit,
    onOver: () -> Unit,
    onInto: () -> Unit,
    onOut: () -> Unit,
    onStop: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .background(Color(0xFF3A3220))
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = 6.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            if (pausedAt != null) "⏸ $pausedAt" else "▶ running…",
            color = IdeColors.className, fontSize = 13.sp, fontWeight = FontWeight.Bold,
        )
        val enabled = pausedAt != null
        val c = if (enabled) IdeColors.surfaceHigh else IdeColors.surface
        Chip("▶ Continue", c) { if (enabled) onContinue() }
        Chip("⤼ Over", c) { if (enabled) onOver() }
        Chip("⤓ Into", c) { if (enabled) onInto() }
        Chip("⤒ Out", c) { if (enabled) onOut() }
        Chip("■ Stop", IdeColors.stop.copy(alpha = 0.4f), onClick = onStop)
    }
}

@Composable
fun DebugPanel(
    debugging: Boolean,
    pause: DebugPause?,
    breakpoints: Map<String, Set<Int>>,
    log: List<String>,
    canDebug: Boolean,
    onStart: () -> Unit,
    onStep: (String) -> Unit,
    onEval: (String) -> Unit,
    onFrame: (StackFrame) -> Unit,
    onBreakpoint: (String, Int) -> Unit,
    onClearBreakpoints: () -> Unit,
) {
    var watch by remember { mutableStateOf("") }
    Column(
        Modifier
            .fillMaxSize()
            .background(IdeColors.background)
            .verticalScroll(rememberScrollState())
            .padding(12.dp),
    ) {
        if (!debugging) {
            Text("Run and Debug", fontWeight = FontWeight.Bold, color = IdeColors.text)
            Text(
                "1. Tap a line number in the editor to add a breakpoint (red ●), or write breakpoint() in your code.\n" +
                    "2. Start debugging. The program stops at each breakpoint: look at your variables, " +
                    "then step line by line.",
                color = IdeColors.dim, fontSize = 13.sp,
            )
            Spacer(Modifier.height(8.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Chip("▶ Start debugging (F5)", if (canDebug) IdeColors.run else IdeColors.surfaceHigh, Color(0xFF11111B)) {
                    if (canDebug) onStart()
                }
                if (breakpoints.isNotEmpty()) Chip("Remove all breakpoints", onClick = onClearBreakpoints)
            }
            SectionTitle("BREAKPOINTS")
            if (breakpoints.isEmpty()) Text("None yet", color = IdeColors.dim, fontSize = 13.sp)
            for ((file, lines) in breakpoints) for (l in lines.sorted()) {
                Text(
                    "● $file:$l", color = IdeColors.text, fontFamily = FontFamily.Monospace, fontSize = 13.sp,
                    modifier = Modifier.fillMaxWidth().clickable { onBreakpoint(file, l) }.padding(vertical = 6.dp),
                )
            }
            if (log.isNotEmpty()) {
                SectionTitle("LAST SESSION")
                log.takeLast(20).forEach { Text(it, color = IdeColors.dim, fontFamily = FontFamily.Monospace, fontSize = 12.sp) }
            }
            return@Column
        }

        DebugToolbar(
            pausedAt = pause?.let { "${it.rel ?: it.file}:${it.line}" },
            onContinue = { onStep("continue") },
            onOver = { onStep("over") },
            onInto = { onStep("into") },
            onOut = { onStep("out") },
            onStop = { onStep("stop") },
        )
        if (pause == null) {
            Text(
                "Running… it will stop at the next breakpoint. Output appears in the Output tab.",
                color = IdeColors.dim, fontSize = 13.sp, modifier = Modifier.padding(top = 8.dp),
            )
            return@Column
        }

        SectionTitle("VARIABLES")
        if (pause.vars.isEmpty()) Text("(none)", color = IdeColors.dim, fontSize = 13.sp)
        var lastScope = ""
        for (v in pause.vars) {
            if (v.scope != lastScope) {
                lastScope = v.scope
                Text(if (v.scope == "local") "Locals" else "Globals", color = IdeColors.keyword, fontSize = 12.sp,
                    modifier = Modifier.padding(top = 4.dp))
            }
            var open by remember(v) { mutableStateOf(false) }
            Column(
                Modifier
                    .fillMaxWidth()
                    .clickable { open = !open }
                    .padding(vertical = 4.dp),
            ) {
                Row {
                    Text(v.name, color = IdeColors.function, fontFamily = FontFamily.Monospace, fontSize = 13.sp)
                    Text("  ${v.type}", color = IdeColors.dim, fontSize = 12.sp)
                }
                SelectionContainer {
                    Text(
                        v.value, color = IdeColors.text, fontFamily = FontFamily.Monospace, fontSize = 12.sp,
                        maxLines = if (open) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }

        SectionTitle("CALL STACK")
        pause.stack.forEach { f ->
            Text(
                "${f.func}   ${f.file.substringAfterLast('/')}:${f.line}",
                color = IdeColors.text, fontFamily = FontFamily.Monospace, fontSize = 13.sp,
                modifier = Modifier.fillMaxWidth().clickable { onFrame(f) }.padding(vertical = 5.dp),
            )
        }

        SectionTitle("WATCH / DEBUG CONSOLE")
        Text("Evaluate any expression in the current scope, e.g. x * 2, df.head(), len(items)",
            color = IdeColors.dim, fontSize = 12.sp)
        Spacer(Modifier.height(4.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            MiniField(watch, { watch = it }, "expression", Modifier.weight(1f), onSubmit = { onEval(watch); watch = "" })
            Spacer(Modifier.width(6.dp))
            Chip("Eval") { onEval(watch); watch = "" }
        }
        log.takeLast(40).forEach {
            SelectionContainer {
                Text(
                    it, color = if (it.startsWith(">")) IdeColors.accent else IdeColors.text,
                    fontFamily = FontFamily.Monospace, fontSize = 12.sp, modifier = Modifier.padding(top = 2.dp),
                )
            }
        }
        Spacer(Modifier.height(40.dp))
    }
}

// ============================================================================
// Docs popup + location list (references, definitions, search results)
// ============================================================================
@Composable
fun DocDialog(title: String, text: String, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title, fontFamily = FontFamily.Monospace, maxLines = 2, overflow = TextOverflow.Ellipsis) },
        text = {
            Box(Modifier.heightIn(max = 460.dp).verticalScroll(rememberScrollState())) {
                SelectionContainer {
                    Text(text, fontFamily = FontFamily.Monospace, fontSize = 13.sp, color = IdeColors.text)
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
    )
}

@Composable
fun LocationsDialog(
    title: String,
    items: List<CodeLocation>,
    relative: (String) -> String,
    onOpen: (CodeLocation) -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title, maxLines = 2, overflow = TextOverflow.Ellipsis) },
        text = {
            LazyColumn(Modifier.heightIn(max = 480.dp)) {
                var lastFile = ""
                val rows = items.map { loc ->
                    val f = relative(loc.path)
                    val header = if (f != lastFile) f else null
                    lastFile = f
                    header to loc
                }
                items(rows) { (header, loc) ->
                    header?.let {
                        Text(
                            it, color = IdeColors.accent, fontSize = 12.sp, fontWeight = FontWeight.Bold,
                            modifier = Modifier.padding(top = 8.dp),
                        )
                    }
                    Column(
                        Modifier
                            .fillMaxWidth()
                            .clickable { onOpen(loc); onDismiss() }
                            .padding(vertical = 6.dp),
                    ) {
                        Text(
                            loc.text.ifEmpty { loc.name }, fontFamily = FontFamily.Monospace, fontSize = 13.sp,
                            color = IdeColors.text, maxLines = 2, overflow = TextOverflow.Ellipsis,
                        )
                        Text("Ln ${loc.line}", fontSize = 11.sp, color = IdeColors.dim)
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
    )
}

// ============================================================================
// Settings
// ============================================================================
@Composable
fun SettingsDialog(
    suggestions: Boolean, onSuggestions: () -> Unit,
    autoClose: Boolean, onAutoClose: () -> Unit,
    lint: Boolean, onLint: () -> Unit,
    formatOnSave: Boolean, onFormatOnSave: () -> Unit,
    fontSize: Float, onFont: (Float) -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Settings") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                SettingRow("Code suggestions (IntelliSense)", "Completions, signatures, snippets", suggestions, onSuggestions)
                SettingRow("Auto-close brackets and quotes", "Typing ( adds ), \" adds \"", autoClose, onAutoClose)
                SettingRow("Live problems", "Syntax errors, undefined names, unused imports (pyflakes)", lint, onLint)
                SettingRow("Format on save", "Run autopep8 when you save", formatOnSave, onFormatOnSave)
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 8.dp)) {
                    Text("Font size ${fontSize.toInt()}", modifier = Modifier.weight(1f))
                    Chip("A−") { onFont(-1f) }
                    Spacer(Modifier.width(6.dp))
                    Chip("A+") { onFont(1f) }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Done") } },
    )
}

@Composable
private fun SettingRow(title: String, subtitle: String, checked: Boolean, onToggle: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable(onClick = onToggle).padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, fontSize = 15.sp)
            Text(subtitle, fontSize = 12.sp, color = IdeColors.dim)
        }
        Switch(checked = checked, onCheckedChange = { onToggle() })
    }
}
