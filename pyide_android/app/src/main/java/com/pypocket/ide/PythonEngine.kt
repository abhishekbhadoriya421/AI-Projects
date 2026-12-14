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

/** What to run: a script file with its folder as working directory. */
data class RunRequest(
    val code: String,
    val filePath: String,          // absolute path, shown in tracebacks / __file__
    val workDir: String,           // the script's folder
    val root: String,              // workspace root, also importable
    val argv: List<String> = emptyList(),
    val stdinText: String = "",
    val reader: InputSource? = null,
)

data class RunResult(
    val ok: Boolean,
    val errorLine: Int?,
    val images: List<ByteArray>,
    val elapsedSeconds: Double,
    val crash: String? = null,
)

data class Suggestion(val name: String, val insert: String, val type: String)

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

    suspend fun complete(code: String, line: Int, column: Int): Completion =
        withContext(completionDispatcher) {
            val c = completer ?: return@withContext Completion.EMPTY
            try {
                val r = c.callAttr("complete", code, line, column)
                val items = r.callAttr("get", "items").asList().map { d ->
                    Suggestion(
                        name = d.callAttr("get", "name").toString(),
                        insert = d.callAttr("get", "insert").toString(),
                        type = d.callAttr("get", "type").toString(),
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
