package com.pypocket.ide

import android.content.Context
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.withStyle
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.pypocket.ide.ui.IdeColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.resume

/** Implemented in Kotlin, called from Python (runner.py) for every line of output. */
interface OutputSink {
    fun write(text: String, isError: Boolean)
}

/** Live terminal input, called from Python's input()/sys.stdin. Blocks until a line is typed. */
interface InputSource {
    fun readLine(): String?
}

/** Called from Python's debugger (on the script thread) when it stops at a line. */
interface DebugController {
    /** Blocks until the user picks: continue, over, into, out, stop or "eval:<expr>". */
    fun paused(file: String, line: Int, varsJson: String, stackJson: String): String
    fun evalResult(text: String)
}

/** What to run: a script file with its folder as working directory. */
data class RunRequest(
    val code: String,
    val filePath: String,          // absolute path, shown in tracebacks / __file__
    val workDir: String,           // the script's folder
    val root: String,              // workspace root, also importable
    val argv: List<String> = emptyList(),
    val stdinText: String = "",
    val reader: InputSource? = null,
    val module: String? = null,    // python -m <module>
    val debug: DebugController? = null,
    val breakpoints: List<String> = emptyList(), // "abs_path:line"
)

/** A place in the code (definition, reference). [path] is absolute; "" for built-ins. */
data class CodeLocation(
    val path: String, val line: Int, val col: Int,
    val name: String, val type: String, val text: String, val doc: String?,
)

/** One lint result, like VS Code's Problems panel. */
data class Problem(
    val line: Int, val col: Int, val end: Int,
    val isError: Boolean, val message: String, val code: String,
)

/** Outline entry (class / function / top-level variable). */
data class CodeSymbol(val name: String, val type: String, val line: Int, val col: Int, val depth: Int)

data class RunResult(
    val ok: Boolean,
    val errorLine: Int?,
    val images: List<ByteArray>,
    val elapsedSeconds: Double,
    val crash: String? = null,
)

data class Suggestion(val name: String, val insert: String, val type: String, val detail: String = "")

data class Completion(
    val items: List<Suggestion>,
    val signature: String?,
    val paramIndex: Int,
) {
    companion object {
        val EMPTY = Completion(emptyList(), null, -1)
    }
}

/**
 * Thin Kotlin wrapper around the embedded CPython (Chaquopy).
 *
 * Scripts run on a dedicated thread with a 64 MB stack: deep recursion in user
 * code then raises a normal Python RecursionError instead of overflowing a small
 * coroutine-pool thread stack and killing the app.
 */
class PythonEngine private constructor(private val appContext: Context) {

    companion object {
        @Volatile private var instance: PythonEngine? = null

        /** One Python per app process, shared by the editor, terminal and Termux server. */
        fun get(context: Context): PythonEngine =
            instance ?: synchronized(this) {
                instance ?: PythonEngine(context.applicationContext).also { instance = it }
            }
    }

    private val busyFlag = AtomicBoolean(false)

    /** True while a script or console line is executing (only one at a time). */
    val busy: Boolean get() = busyFlag.get()

    @Volatile private var runner: PyObject? = null
    @Volatile private var completer: PyObject? = null
    @Volatile private var lang: PyObject? = null

    /** jedi is not thread-safe: all completion calls go through one thread. */
    private val completionDispatcher = Executors.newSingleThreadExecutor { r ->
        Thread(null, r, "py-complete", 16L shl 20).apply { isDaemon = true }
    }.asCoroutineDispatcher()

    val isReady: Boolean get() = runner != null

    /** First launch extracts the Python stdlib and packages from the APK (a few seconds). */
    suspend fun start(): Unit = withContext(Dispatchers.IO) {
        synchronized(this@PythonEngine) {
            if (runner != null) return@withContext
            if (!Python.isStarted()) Python.start(AndroidPlatform(appContext))
            val py = Python.getInstance()
            completer = py.getModule("completer")
            lang = py.getModule("langserver")
            runner = py.getModule("runner")
        }
    }

    /** Runs [block] on a fresh big-stack thread; null if something else is already running. */
    private suspend fun <T> onPythonThread(block: () -> T): T? {
        if (!busyFlag.compareAndSet(false, true)) return null
        return suspendCancellableCoroutine { cont ->
            Thread(null, {
                val r: T? = try { block() } catch (t: Throwable) { null } finally { busyFlag.set(false) }
                cont.resume(r)
            }, "py-run", 64L shl 20).start()
        }
    }

    /** Pre-imports numpy / pandas / matplotlib / sklearn; returns a status line. */
    suspend fun warmup(): String = withContext(Dispatchers.IO) {
        runner?.callAttr("warmup")?.toString() ?: "Python not started"
    }

    suspend fun warmupCompleter() = withContext(completionDispatcher) {
        runCatching { completer?.callAttr("warmup") }
    }

    /** Runs a script. Returns null if another script/console line is still running. */
    suspend fun run(req: RunRequest, sink: OutputSink): RunResult? =
        onPythonThread {
            try {
                execute(req, sink)
            } catch (t: Throwable) {
                RunResult(false, null, emptyList(), 0.0, crash = t.toString())
            }
        }

    private fun execute(req: RunRequest, sink: OutputSink): RunResult {
        val r = runner ?: return RunResult(false, null, emptyList(), 0.0, "Python is not ready yet")
        val res = r.callAttr(
            "run_code", req.code, req.stdinText, req.workDir, sink,
            req.filePath, req.argv.toTypedArray(), req.reader, req.root,
            req.module, req.debug, req.breakpoints.toTypedArray(),
        )
        val images = res.callAttr("get", "images").asList()
            .map { it.toJava(ByteArray::class.java) }
        return RunResult(
            ok = res.callAttr("get", "ok").toBoolean(),
            errorLine = res.callAttr("get", "error_line")?.toInt(),
            images = images,
            elapsedSeconds = res.callAttr("get", "elapsed").toDouble(),
        )
    }

    /**
     * One line of the interactive console. Returns (needsMoreLines, plots),
     * or null if a script is running. A SystemExit (exit()) is reported as
     * needsMore = null.
     */
    suspend fun replPush(line: String, cwd: String, sink: OutputSink, reader: InputSource?): Pair<Boolean?, List<ByteArray>>? =
        onPythonThread<Pair<Boolean?, List<ByteArray>>> {
            val r = runner ?: return@onPythonThread Pair(false, emptyList<ByteArray>())
            try {
                val more = r.callAttr("repl_push", line, sink, cwd, reader).toBoolean()
                val imgs = r.callAttr("repl_images").asList().map { it.toJava(ByteArray::class.java) }
                Pair(more, imgs)
            } catch (e: Exception) {
                if (e.toString().contains("SystemExit")) Pair(null, emptyList())
                else {
                    sink.write("$e\n", true)
                    Pair(false, emptyList())
                }
            }
        }

    /** Runs a selection in the console namespace (VS Code: Run Selection in Terminal). */
    suspend fun replExec(code: String, cwd: String, sink: OutputSink, reader: InputSource?): List<ByteArray>? =
        onPythonThread<List<ByteArray>> {
            val r = runner ?: return@onPythonThread emptyList()
            try {
                r.callAttr("repl_exec", code, sink, cwd, reader)
                r.callAttr("repl_images").asList().map { it.toJava(ByteArray::class.java) }
            } catch (e: Exception) {
                sink.write("$e\n", true)
                emptyList()
            }
        }

    fun replReset() {
        runCatching { runner?.callAttr("repl_reset") }
    }

    suspend fun pipList(): String = withContext(Dispatchers.IO) {
        runCatching { runner?.callAttr("pip_list")?.toString() ?: "Python not started\n" }
            .getOrElse { "pip list failed: $it\n" }
    }

    /** Raises KeyboardInterrupt inside the running script. */
    suspend fun stop(): Boolean = withContext(Dispatchers.IO) {
        runCatching { runner?.callAttr("stop")?.toBoolean() == true }.getOrDefault(false)
    }

    /** Runs [block] with the langserver module on the jedi thread; null if unavailable or it failed. */
    suspend fun <T> langCall(block: (PyObject) -> T): T? = withContext(completionDispatcher) {
        val l = lang ?: return@withContext null
        try { block(l) } catch (e: Exception) { null }
    }

    suspend fun complete(code: String, line: Int, column: Int, path: String? = null, root: String? = null): Completion =
        withContext(completionDispatcher) {
            val c = completer ?: return@withContext Completion.EMPTY
            try {
                val r = c.callAttr("complete", code, line, column, path, root)
                val items = r.callAttr("get", "items").asList().map { d ->
                    Suggestion(
                        name = d.callAttr("get", "name").toString(),
                        insert = d.callAttr("get", "insert").toString(),
                        type = d.callAttr("get", "type").toString(),
                        detail = d.callAttr("get", "detail")?.toString() ?: "",
                    )
                }
                Completion(
                    items = items,
                    signature = r.callAttr("get", "signature")?.toString(),
                    paramIndex = r.callAttr("get", "param")?.toInt() ?: -1,
                )
            } catch (e: Exception) {
                Completion.EMPTY
            }
        }
}

// ============================================================================
// Language features (langserver.py), all on the single jedi thread
// ============================================================================
private fun PyObject.str(key: String): String = callAttr("get", key)?.toString() ?: ""
private fun PyObject.int(key: String): Int = callAttr("get", key)?.toInt() ?: 0

private fun toLocation(d: PyObject) = CodeLocation(
    path = d.str("path"), line = d.int("line"), col = d.int("col"),
    name = d.str("name"), type = d.str("type"), text = d.str("text"),
    doc = d.callAttr("get", "doc")?.toString(),
)

suspend fun PythonEngine.doc(code: String, line: Int, col: Int, path: String, root: String): String? =
    langCall { it.callAttr("doc", code, line, col, path, root)?.toString() }

suspend fun PythonEngine.completionDoc(code: String, line: Int, col: Int, path: String, root: String, name: String): String? =
    langCall { it.callAttr("completion_doc", code, line, col, path, root, name)?.toString() }

suspend fun PythonEngine.goto(code: String, line: Int, col: Int, path: String, root: String): List<CodeLocation> =
    langCall { l -> l.callAttr("goto", code, line, col, path, root).asList().map(::toLocation) } ?: emptyList()

suspend fun PythonEngine.references(code: String, line: Int, col: Int, path: String, root: String): List<CodeLocation> =
    langCall { l -> l.callAttr("references", code, line, col, path, root).asList().map(::toLocation) } ?: emptyList()

/** Returns (absolute path -> new text) or an error message. */
suspend fun PythonEngine.rename(
    code: String, line: Int, col: Int, path: String, root: String, newName: String,
): Pair<Map<String, String>, String?> =
    langCall { l ->
        val r = l.callAttr("rename", code, line, col, path, root, newName)
        val err = r.callAttr("get", "error")?.toString()
        val files = r.callAttr("get", "files")?.asMap()
            ?.map { (k, v) -> k.toString() to v.toString() }?.toMap() ?: emptyMap()
        files to err
    } ?: (emptyMap<String, String>() to "Python isn't ready")

suspend fun PythonEngine.outline(code: String, path: String, root: String): List<CodeSymbol> =
    langCall { l ->
        l.callAttr("outline", code, path, root).asList().map { d ->
            CodeSymbol(d.str("name"), d.str("type"), d.int("line"), d.int("col"), d.int("depth"))
        }
    } ?: emptyList()

suspend fun PythonEngine.diagnostics(code: String, path: String): List<Problem> =
    langCall { l ->
        l.callAttr("diagnostics", code, path).asList().map { d ->
            Problem(d.int("line"), d.int("col"), d.int("end"), d.str("severity") == "error", d.str("message"), d.str("code"))
        }
    } ?: emptyList()

suspend fun PythonEngine.formatCode(code: String): String? =
    langCall { it.callAttr("format_code", code)?.toString() }

/**
 * Collects streamed stdout/stderr from the Python thread. The UI polls
 * [version] a few times per second while a script runs and re-renders only when
 * it changed, so a tight print() loop cannot flood the main thread. Old output
 * is trimmed past [maxChars] so an endless loop cannot run the app out of memory.
 */
class ConsoleBuffer(private val maxChars: Int = 150_000) : OutputSink {
    companion object {
        const val NORMAL = 0
        const val ERROR = 1
        const val PROMPT = 2   // terminal prompt + typed command
        const val INFO = 3     // dim hints
    }

    private class Segment(val kind: Int) {
        val text = StringBuilder()
    }

    private val segments = ArrayDeque<Segment>()
    private var total = 0
    private var trimmed = false

    @Volatile var version = 0L
        private set

    override fun write(text: String, isError: Boolean) = append(text, if (isError) ERROR else NORMAL)

    /** Named differently from write() so Python never sees two overloads. */
    @Synchronized
    fun append(text: String, kind: Int) {
        if (text.isEmpty()) return
        val clean = text.replace("\r\n", "\n")
        val last = segments.lastOrNull()
        val seg = if (last != null && last.kind == kind) last
        else Segment(kind).also { segments.addLast(it) }
        seg.text.append(clean)
        total += clean.length
        while (total > maxChars && segments.isNotEmpty()) {
            val first = segments.first()
            val excess = total - maxChars
            if (first.text.length <= excess) {
                segments.removeFirst()
                total -= first.text.length
            } else {
                first.text.delete(0, excess)
                total -= excess
            }
            trimmed = true
        }
        version++
    }

    @Synchronized
    fun clear() {
        segments.clear()
        total = 0
        trimmed = false
        version++
    }

    @Synchronized
    fun isEmpty(): Boolean = total == 0

    @Synchronized
    fun toAnnotated(): AnnotatedString = buildAnnotatedString {
        if (trimmed) {
            withStyle(SpanStyle(color = IdeColors.dim, fontStyle = FontStyle.Italic)) {
                append("… earlier output trimmed …\n")
            }
        }
        for (s in segments) {
            when (s.kind) {
                ERROR -> withStyle(SpanStyle(color = IdeColors.error)) { append(s.text) }
                PROMPT -> withStyle(SpanStyle(color = IdeColors.run)) { append(s.text) }
                INFO -> withStyle(SpanStyle(color = IdeColors.dim)) { append(s.text) }
                else -> append(s.text)
            }
        }
    }
}
