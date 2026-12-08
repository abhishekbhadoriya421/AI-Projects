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
    fun process(old: TextFieldValue, incoming: TextFieldValue): TextFieldValue {
        val v = normalizeQuotes(incoming)
        if (v.text == old.text) return v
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
}
