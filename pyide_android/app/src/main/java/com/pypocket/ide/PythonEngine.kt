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
import kotlin.coroutines.resume

/** Implemented in Kotlin, called from Python (runner.py) for every line of output. */
interface OutputSink {
    fun write(text: String, isError: Boolean)
}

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
class PythonEngine(private val appContext: Context) {

    @Volatile private var runner: PyObject? = null
    @Volatile private var completer: PyObject? = null

    /** jedi is not thread-safe: all completion calls go through one thread. */
    private val completionDispatcher = Executors.newSingleThreadExecutor { r ->
        Thread(null, r, "py-complete", 16L shl 20).apply { isDaemon = true }
    }.asCoroutineDispatcher()

    val isReady: Boolean get() = runner != null

    /** First launch extracts the Python stdlib and packages from the APK (a few seconds). */
    suspend fun start() = withContext(Dispatchers.IO) {
        if (!Python.isStarted()) Python.start(AndroidPlatform(appContext))
        val py = Python.getInstance()
        runner = py.getModule("runner")
        completer = py.getModule("completer")
    }

    /** Pre-imports numpy / pandas / matplotlib / sklearn; returns a status line. */
    suspend fun warmup(): String = withContext(Dispatchers.IO) {
        runner?.callAttr("warmup")?.toString() ?: "Python not started"
    }

    suspend fun warmupCompleter() = withContext(completionDispatcher) {
        runCatching { completer?.callAttr("warmup") }
    }

    suspend fun run(code: String, stdin: String, workDir: String, sink: OutputSink): RunResult =
        suspendCancellableCoroutine { cont ->
            val thread = Thread(null, {
                val result = try {
                    execute(code, stdin, workDir, sink)
                } catch (t: Throwable) {
                    RunResult(false, null, emptyList(), 0.0, crash = t.toString())
                }
                cont.resume(result)
            }, "py-run", 64L shl 20)
            thread.start()
        }

    private fun execute(code: String, stdin: String, workDir: String, sink: OutputSink): RunResult {
        val r = runner ?: return RunResult(false, null, emptyList(), 0.0, "Python is not ready yet")
        val res = r.callAttr("run_code", code, stdin, workDir, sink)
        val images = res.callAttr("get", "images").asList()
            .map { it.toJava(ByteArray::class.java) }
        return RunResult(
            ok = res.callAttr("get", "ok").toBoolean(),
            errorLine = res.callAttr("get", "error_line")?.toInt(),
            images = images,
            elapsedSeconds = res.callAttr("get", "elapsed").toDouble(),
        )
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
    private class Segment(val isError: Boolean) {
        val text = StringBuilder()
    }

    private val segments = ArrayDeque<Segment>()
    private var total = 0
    private var trimmed = false

    @Volatile var version = 0L
        private set

    @Synchronized
    override fun write(text: String, isError: Boolean) {
        if (text.isEmpty()) return
        val clean = text.replace("\r\n", "\n")
        val last = segments.lastOrNull()
        val seg = if (last != null && last.isError == isError) last
        else Segment(isError).also { segments.addLast(it) }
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
            if (s.isError) withStyle(SpanStyle(color = IdeColors.error)) { append(s.text) }
            else append(s.text)
        }
    }
}
