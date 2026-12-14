package com.pypocket.ide.ui

import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue

/** Pure text-editing helpers: no Compose state, easy to reason about. */
object EditorLogic {
    const val INDENT = "    "
    private val DEDENT_AFTER = Regex("^\\s*(return|pass|break|continue|raise)\\b.*")

    /**
     * Post-processes every keystroke coming from the soft keyboard:
     *  - converts the phone keyboard's “smart quotes” into real Python quotes
     *  - Enter keeps the current indentation, adds a level after ':' and
     *    drops one after return/pass/break/continue/raise
     *  - Backspace inside leading indentation removes a whole 4-space level
     */
    fun process(old: TextFieldValue, incoming: TextFieldValue, autoClose: Boolean = true): TextFieldValue {
        val v = normalizeQuotes(incoming)
        if (v.text == old.text) return v
        if (autoClose) autoClosePairs(old, v)?.let { return it }
        val sel = v.selection
        val oldSel = old.selection

        // --- Auto-indent on newline -------------------------------------------
        if (sel.collapsed && oldSel.collapsed &&
            v.text.length == old.text.length + 1 &&
            sel.start > 0 && v.text[sel.start - 1] == '\n' &&
            oldSel.start == sel.start - 1
        ) {
            val before = v.text.substring(0, sel.start - 1)
            val lineStart = before.lastIndexOf('\n') + 1
            val line = before.substring(lineStart)
            var indent = line.takeWhile { it == ' ' || it == '\t' }
            val code = stripComment(line).trimEnd()
            if (code.endsWith(":")) {
                indent += INDENT
            } else if (DEDENT_AFTER.matches(code)) {
                indent = indent.dropLast(INDENT.length.coerceAtMost(indent.length))
            }
            if (indent.isNotEmpty()) {
                val text = v.text.substring(0, sel.start) + indent + v.text.substring(sel.start)
                return TextFieldValue(text, TextRange(sel.start + indent.length))
            }
            return v
        }

        // --- Smart backspace through indentation -----------------------------
        if (sel.collapsed && oldSel.collapsed &&
            v.text.length == old.text.length - 1 &&
            sel.start == oldSel.start - 1 &&
            old.text[sel.start] == ' '
        ) {
            val lineStart = v.text.lastIndexOf('\n', (sel.start - 1).coerceAtLeast(0))
                .let { if (sel.start == 0) 0 else it + 1 }
            val prefix = v.text.substring(lineStart, sel.start)
            if (prefix.isNotEmpty() && prefix.all { it == ' ' }) {
                val oldCol = prefix.length + 1
                val target = ((oldCol - 1) / INDENT.length) * INDENT.length
                val newStart = lineStart + target
                if (newStart < sel.start) {
                    val text = v.text.removeRange(newStart, sel.start)
                    return TextFieldValue(text, TextRange(newStart))
                }
            }
        }
        return v
    }

    fun normalizeQuotes(v: TextFieldValue): TextFieldValue {
        val t = v.text
        if (t.none { it == '“' || it == '”' || it == '„' || it == '‘' || it == '’' }) return v
        val fixed = t.replace('“', '"').replace('”', '"').replace('„', '"')
            .replace('‘', '\'').replace('’', '\'')
        return v.copy(text = fixed) // same length, so selection stays valid
    }

    private fun stripComment(line: String): String {
        var quote: Char? = null
        var i = 0
        while (i < line.length) {
            val c = line[i]
            when {
                quote != null && c == '\\' -> i++
                quote != null && c == quote -> quote = null
                quote == null && (c == '"' || c == '\'') -> quote = c
                quote == null && c == '#' -> return line.substring(0, i)
            }
            i++
        }
        return line
    }

    /** Replace the selection with [s] and put the cursor after it. */
    fun insert(v: TextFieldValue, s: String): TextFieldValue {
        val start = v.selection.min
        val end = v.selection.max
        val text = v.text.substring(0, start) + s + v.text.substring(end)
        return TextFieldValue(text, TextRange(start + s.length))
    }

    fun moveCursor(v: TextFieldValue, delta: Int): TextFieldValue {
        val pos = (v.selection.end + delta).coerceIn(0, v.text.length)
        return v.copy(selection = TextRange(pos), composition = null)
    }

    /** Remove up to one indentation level from the start of the cursor's line. */
    fun dedent(v: TextFieldValue): TextFieldValue {
        val cursor = v.selection.start
        val lineStart = if (cursor == 0) 0 else v.text.lastIndexOf('\n', cursor - 1) + 1
        var n = 0
        while (n < INDENT.length && lineStart + n < v.text.length && v.text[lineStart + n] == ' ') n++
        if (n == 0) return v
        val text = v.text.removeRange(lineStart, lineStart + n)
        val newCursor = (cursor - n).coerceAtLeast(lineStart)
        return TextFieldValue(text, TextRange(newCursor))
    }

    /** The identifier being typed just before the cursor ("np.ara|" -> "ara"). */
    fun wordBeforeCursor(v: TextFieldValue): String {
        val end = v.selection.start
        var i = end
        while (i > 0 && (v.text[i - 1].isLetterOrDigit() || v.text[i - 1] == '_')) i--
        return v.text.substring(i, end)
    }

    /** Swap the word being typed for a chosen suggestion. */
    fun applySuggestion(v: TextFieldValue, insertText: String, addParen: Boolean): TextFieldValue {
        val cursor = v.selection.start
        val word = wordBeforeCursor(v)
        val start = cursor - word.length
        val nextIsParen = cursor < v.text.length && v.text[cursor] == '('
        val suffix = if (addParen && !nextIsParen) "(" else ""
        val text = v.text.substring(0, start) + insertText + suffix + v.text.substring(cursor)
        return TextFieldValue(text, TextRange(start + insertText.length + suffix.length))
    }

    /** 1-based line and 0-based column of the cursor, as jedi expects. */
    fun lineAndColumn(v: TextFieldValue): Pair<Int, Int> {
        val pos = v.selection.start.coerceIn(0, v.text.length)
        var line = 1
        var lineStart = 0
        for (i in 0 until pos) {
            if (v.text[i] == '\n') {
                line++
                lineStart = i + 1
            }
        }
        return line to (pos - lineStart)
    }

    /** Character range of a 1-based line number (without its newline). */
    fun lineRange(text: String, line: Int): TextRange {
        var start = 0
        repeat(line - 1) {
            val nl = text.indexOf('\n', start)
            if (nl < 0) return TextRange(text.length)
            start = nl + 1
        }
        val end = text.indexOf('\n', start).let { if (it < 0) text.length else it }
        return TextRange(start, end)
    }

    // =====================================================================
    // VS Code editing commands
    // =====================================================================
    private val PAIRS = mapOf('(' to ')', '[' to ']', '{' to '}', '"' to '"', '\'' to '\'')

    /**
     * Auto-closing brackets and quotes, like VS Code:
     *  - typing ( [ { " ' adds the closing one after the cursor
     *  - typing a closer right before the same closer just steps over it
     *  - Backspace between an empty pair deletes both
     * Returns null when the keystroke isn't one of these cases.
     */
    private fun autoClosePairs(old: TextFieldValue, v: TextFieldValue): TextFieldValue? {
        val sel = v.selection
        val oldSel = old.selection
        if (!sel.collapsed || !oldSel.collapsed) return null
        val t = v.text
        // ---- one character typed ------------------------------------------
        if (t.length == old.text.length + 1 && sel.start == oldSel.start + 1 && sel.start > 0) {
            val c = t[sel.start - 1]
            val next = t.getOrNull(sel.start)
            val prev = t.getOrNull(sel.start - 2)
            // Step over an existing closer / closing quote.
            if ((c == ')' || c == ']' || c == '}' || c == '"' || c == '\'') && next == c) {
                val isQuote = c == '"' || c == '\''
                if (!isQuote || prev != '\\') {
                    return TextFieldValue(t.removeRange(sel.start, sel.start + 1), TextRange(sel.start))
                }
            }
            val closer = PAIRS[c] ?: return null
            val nextOk = next == null || next.isWhitespace() || next in ")]}:,;"
            if (!nextOk) return null
            if (c == '"' || c == '\'') {
                // Not after a letter (don't, f"…" is fine since f is a prefix), not inside triple quotes.
                if (prev != null && (prev.isLetterOrDigit() && prev !in "frbuFRBU")) return null
                if (prev == c) return null
                if (inStringOrComment(t, sel.start - 1)) return null
            } else if (inStringOrComment(t, sel.start - 1)) {
                return null
            }
            return TextFieldValue(t.substring(0, sel.start) + closer + t.substring(sel.start), TextRange(sel.start))
        }
        // ---- Backspace inside an empty pair -------------------------------
        if (t.length == old.text.length - 1 && sel.start == oldSel.start - 1) {
            val removed = old.text[sel.start]
            val after = t.getOrNull(sel.start)
            if (PAIRS[removed] != null && after == PAIRS[removed]) {
                return TextFieldValue(t.removeRange(sel.start, sel.start + 1), TextRange(sel.start))
            }
        }
        return null
    }

    /** Rough check: is position [pos] inside a string or comment on its line? */
    private fun inStringOrComment(text: String, pos: Int): Boolean {
        val lineStart = text.lastIndexOf('\n', (pos - 1).coerceAtLeast(0)).let { if (pos == 0) 0 else it + 1 }
        var quote: Char? = null
        var i = lineStart
        while (i < pos) {
            val c = text[i]
            when {
                quote != null && c == '\\' -> i++
                quote != null && c == quote -> quote = null
                quote == null && (c == '"' || c == '\'') -> quote = c
                quote == null && c == '#' -> return true
            }
            i++
        }
        return quote != null
    }

    /** Start offsets of the lines touched by the selection: [firstLineStart, lastLineEnd). */
    private fun selectedLines(v: TextFieldValue): IntRange {
        val t = v.text
        val a = v.selection.min
        var b = v.selection.max
        // A selection ending right at a line start doesn't include that line.
        if (b > a && b > 0 && t[b - 1] == '\n') b--
        val start = if (a == 0) 0 else t.lastIndexOf('\n', a - 1) + 1
        val end = t.indexOf('\n', b).let { if (it < 0) t.length else it }
        return start until end
    }

    /** Ctrl+/ : comment or uncomment the selected lines. */
    fun toggleComment(v: TextFieldValue): TextFieldValue {
        val r = selectedLines(v)
        val t = v.text
        val block = t.substring(r.first, r.last + 1)
        val lines = block.split('\n')
        val code = lines.filter { it.isNotBlank() }
        val allCommented = code.isNotEmpty() && code.all { it.trimStart().startsWith("#") }
        val minIndent = code.minOfOrNull { l -> l.takeWhile { it == ' ' }.length } ?: 0
        val newLines = lines.map { l ->
            when {
                l.isBlank() -> l
                allCommented -> {
                    val i = l.indexOf('#')
                    val after = if (l.getOrNull(i + 1) == ' ') i + 2 else i + 1
                    l.substring(0, i) + l.substring(after)
                }
                else -> l.substring(0, minIndent) + "# " + l.substring(minIndent)
            }
        }
        val newBlock = newLines.joinToString("\n")
        val text = t.substring(0, r.first) + newBlock + t.substring(r.last + 1)
        val delta = newBlock.length - block.length
        val sel = if (v.selection.collapsed) {
            TextRange((v.selection.start + (newLines.first().length - lines.first().length)).coerceIn(r.first, r.first + newBlock.length))
        } else {
            TextRange(r.first, r.first + newBlock.length)
        }
        return TextFieldValue(text, if (delta == 0) v.selection else sel)
    }

    /** Shift+Alt+Down: duplicate the current line(s) below. */
    fun duplicateLines(v: TextFieldValue): TextFieldValue {
        val r = selectedLines(v)
        val block = v.text.substring(r.first, r.last + 1)
        val insertAt = r.last + 1
        val text = v.text.substring(0, insertAt) + "\n" + block + v.text.substring(insertAt)
        val shift = block.length + 1
        return TextFieldValue(text, TextRange(v.selection.start + shift, v.selection.end + shift))
    }

    /** Alt+Up / Alt+Down: move the current line(s). */
    fun moveLines(v: TextFieldValue, up: Boolean): TextFieldValue {
        val t = v.text
        val r = selectedLines(v)
        val block = t.substring(r.first, r.last + 1)
        if (up) {
            if (r.first == 0) return v
            val prevStart = if (r.first - 1 == 0) 0 else t.lastIndexOf('\n', r.first - 2) + 1
            val prevLine = t.substring(prevStart, r.first - 1)
            val text = t.substring(0, prevStart) + block + "\n" + prevLine + t.substring(r.last + 1)
            val shift = -(prevLine.length + 1)
            return TextFieldValue(text, TextRange(v.selection.start + shift, v.selection.end + shift))
        } else {
            if (r.last + 1 >= t.length) return v
            val nextEnd = t.indexOf('\n', r.last + 2).let { if (it < 0) t.length else it }
            val nextLine = t.substring(r.last + 2, nextEnd)
            val text = t.substring(0, r.first) + nextLine + "\n" + block + t.substring(nextEnd)
            val shift = nextLine.length + 1
            return TextFieldValue(text, TextRange(v.selection.start + shift, v.selection.end + shift))
        }
    }

    /** Ctrl+Shift+K: delete the current line(s). */
    fun deleteLines(v: TextFieldValue): TextFieldValue {
        val t = v.text
        val r = selectedLines(v)
        val from = r.first
        val to = if (r.last + 1 < t.length) r.last + 2 else r.last + 1
        val realFrom = if (to == r.last + 1 && from > 0) from - 1 else from
        val text = t.substring(0, realFrom) + t.substring(to.coerceAtMost(t.length))
        return TextFieldValue(text, TextRange(realFrom.coerceAtMost(text.length)))
    }

    /** Tab / Shift+Tab with a multi-line selection: indent or outdent every line. */
    fun indentLines(v: TextFieldValue, outdent: Boolean): TextFieldValue {
        val r = selectedLines(v)
        val block = v.text.substring(r.first, r.last + 1)
        val lines = block.split('\n')
        val newLines = lines.map { l ->
            if (outdent) l.removePrefix(l.take(INDENT.length).takeWhile { it == ' ' })
            else if (l.isBlank()) l else INDENT + l
        }
        val newBlock = newLines.joinToString("\n")
        val text = v.text.substring(0, r.first) + newBlock + v.text.substring(r.last + 1)
        return TextFieldValue(text, TextRange(r.first, r.first + newBlock.length))
    }

    /** Replaces the typed word with a snippet: indents its lines and puts the cursor at $0. */
    fun applySnippet(v: TextFieldValue, body: String): TextFieldValue {
        val cursor = v.selection.start
        val word = wordBeforeCursor(v)
        val start = cursor - word.length
        val lineStart = if (start == 0) 0 else v.text.lastIndexOf('\n', start - 1) + 1
        val indent = v.text.substring(lineStart, start).takeWhile { it == ' ' || it == '\t' }
        val expanded = body.replace("\n", "\n" + indent)
        val marker = expanded.indexOf("\$0")
        val clean = expanded.replace("\$0", "")
        val text = v.text.substring(0, start) + clean + v.text.substring(cursor)
        val pos = start + if (marker >= 0) marker else clean.length
        return TextFieldValue(text, TextRange(pos))
    }

    /** The identifier under (or right before) the cursor, e.g. for Rename Symbol. */
    fun wordAt(v: TextFieldValue): String {
        val t = v.text
        var a = v.selection.start.coerceIn(0, t.length)
        var b = a
        while (a > 0 && (t[a - 1].isLetterOrDigit() || t[a - 1] == '_')) a--
        while (b < t.length && (t[b].isLetterOrDigit() || t[b] == '_')) b++
        return t.substring(a, b)
    }

    /** Text offset of 1-based [line] and 0-based [col]. */
    fun offsetOf(text: String, line: Int, col: Int): Int {
        var start = 0
        repeat((line - 1).coerceAtLeast(0)) {
            val nl = text.indexOf('\n', start)
            if (nl < 0) return text.length
            start = nl + 1
        }
        val end = text.indexOf('\n', start).let { if (it < 0) text.length else it }
        return (start + col).coerceIn(start, end)
    }

    /** The selected text, or the cursor's whole line when nothing is selected. */
    fun selectionOrLine(v: TextFieldValue): String {
        if (!v.selection.collapsed) return v.text.substring(v.selection.min, v.selection.max)
        val r = lineRange(v.text, lineAndColumn(v).first)
        return v.text.substring(r.min, r.max)
    }
}
