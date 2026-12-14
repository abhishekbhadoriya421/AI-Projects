package com.pypocket.ide.ui

import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.input.OffsetMapping
import androidx.compose.ui.text.input.TransformedText
import androidx.compose.ui.text.input.VisualTransformation

/**
 * Regex-based Python tokenizer producing colour spans. It only adds styles, never
 * changes characters, so the editor can use an identity offset mapping.
 */
object PythonHighlighter {

    private val KEYWORDS = setOf(
        "and", "as", "assert", "async", "await", "break", "class", "continue", "def",
        "del", "elif", "else", "except", "finally", "for", "from", "global", "if",
        "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise",
        "return", "try", "while", "with", "yield", "match", "case",
    )
    private val CONSTANTS = setOf("True", "False", "None", "NotImplemented", "Ellipsis")
    private val BUILTINS = setOf(
        "abs", "all", "any", "ascii", "bin", "bool", "breakpoint", "bytearray", "bytes",
        "callable", "chr", "classmethod", "compile", "complex", "delattr", "dict", "dir",
        "divmod", "enumerate", "eval", "exec", "filter", "float", "format", "frozenset",
        "getattr", "globals", "hasattr", "hash", "help", "hex", "id", "input", "int",
        "isinstance", "issubclass", "iter", "len", "list", "locals", "map", "max",
        "memoryview", "min", "next", "object", "oct", "open", "ord", "pow", "print",
        "property", "range", "repr", "reversed", "round", "set", "setattr", "slice",
        "sorted", "staticmethod", "str", "sum", "super", "tuple", "type", "vars", "zip",
        "Exception", "ValueError", "TypeError", "KeyError", "IndexError", "ZeroDivisionError",
        "RuntimeError", "AttributeError", "ImportError", "StopIteration", "NameError",
        "FileNotFoundError", "OSError", "NotImplementedError", "AssertionError",
    )

    // Group numbers: 1 triple-quoted string, 2 string, 3 comment, 4 decorator,
    // 5 number, 6 identifier. Unterminated strings run to end of line / file so
    // the colouring while typing looks like a real IDE's.
    private val TOKEN = Regex(
        "([rRbBfFuU]{0,2}(?:'''[\\s\\S]*?(?:'''|\\z)|\"\"\"[\\s\\S]*?(?:\"\"\"|\\z)))" +
            "|([rRbBfFuU]{0,2}(?:'(?:\\\\.|[^'\\\\\\n])*'?|\"(?:\\\\.|[^\"\\\\\\n])*\"?))" +
            "|(#[^\\n]*)" +
            "|(@[A-Za-z_][\\w.]*)" +
            "|(\\b(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\\d[\\d_]*(?:\\.[\\d_]*)?(?:[eE][+-]?\\d+)?[jJ]?))" +
            "|([A-Za-z_]\\w*)"
    )

    private val sKeyword = SpanStyle(color = IdeColors.keyword)
    private val sString = SpanStyle(color = IdeColors.string)
    private val sComment = SpanStyle(color = IdeColors.comment, fontStyle = FontStyle.Italic)
    private val sDecorator = SpanStyle(color = IdeColors.decorator)
    private val sNumber = SpanStyle(color = IdeColors.number)
    private val sConstant = SpanStyle(color = IdeColors.constant)
    private val sFunction = SpanStyle(color = IdeColors.function)
    private val sClass = SpanStyle(color = IdeColors.className)
    private val sBuiltin = SpanStyle(color = IdeColors.builtin)
    private val sSelf = SpanStyle(color = IdeColors.self, fontStyle = FontStyle.Italic)

    private var cacheText: String? = null
    private var cacheResult: AnnotatedString? = null

    @Synchronized
    fun highlight(text: String): AnnotatedString {
        if (text == cacheText) cacheResult?.let { return it }
        val result = buildAnnotatedString {
            append(text)
            var prevWord: String? = null
            for (m in TOKEN.findAll(text)) {
                val start = m.range.first
                val end = m.range.last + 1
                val g = m.groups
                val style: SpanStyle? = when {
                    g[1] != null || g[2] != null -> sString
                    g[3] != null -> sComment
                    g[4] != null -> sDecorator
                    g[5] != null -> sNumber
                    else -> {
                        val w = m.value
                        when {
                            prevWord == "def" -> sFunction
                            prevWord == "class" -> sClass
                            w in KEYWORDS -> sKeyword
                            w in CONSTANTS -> sConstant
                            w == "self" || w == "cls" -> sSelf
                            nextNonSpace(text, end) == '(' -> if (w in BUILTINS) sBuiltin else sFunction
                            w in BUILTINS -> sBuiltin
                            else -> null
                        }
                    }
                }
                prevWord = if (g[6] != null) m.value else null
                if (style != null) addStyle(style, start, end)
            }
        }
        cacheText = text
        cacheResult = result
        return result
    }

    private fun nextNonSpace(text: String, from: Int): Char? {
        var i = from
        while (i < text.length && text[i] == ' ') i++
        return if (i < text.length) text[i] else null
    }
}

/** Extra styling on top of the colours: problem underlines, find matches. */
data class Mark(val start: Int, val end: Int, val style: SpanStyle)

class PythonVisualTransformation(
    private val marks: List<Mark> = emptyList(),
    private val python: Boolean = true,
) : VisualTransformation {
    override fun filter(text: AnnotatedString): TransformedText {
        val base = if (python) PythonHighlighter.highlight(text.text) else AnnotatedString(text.text)
        if (marks.isEmpty()) return TransformedText(base, OffsetMapping.Identity)
        val b = AnnotatedString.Builder(base)
        val n = text.length
        for (m in marks) {
            val s = m.start.coerceIn(0, n)
            val e = m.end.coerceIn(s, n)
            if (e > s) b.addStyle(m.style, s, e)
        }
        return TransformedText(b.toAnnotatedString(), OffsetMapping.Identity)
    }

    // Recreated whenever marks change; equality lets Compose skip identical ones.
    override fun equals(other: Any?) =
        other is PythonVisualTransformation && other.marks == marks && other.python == python

    override fun hashCode() = marks.hashCode() * 31 + python.hashCode()
}
