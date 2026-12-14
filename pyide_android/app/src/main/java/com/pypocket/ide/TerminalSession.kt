package com.pypocket.ide

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.AnnotatedString
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.util.Locale
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * The Terminal tab: a command line inside the app.
 *
 * Normal commands (ls, cd, mkdir, cat, rm, cp, mv, grep, echo…) run in Android's
 * own shell (/system/bin/sh + toybox) inside the workspace folder. A few
 * commands are handled by PyPocket itself, because Android has no `python`
 * program: python / python3 / py, pip list, code / open, clear, help.
 *
 * Each shell command runs as its own `sh -c` process (so it gets the keyboard
 * to itself and Ctrl+C can kill it); the folder it ends in is reported back
 * through an invisible marker, which makes `cd` stick between commands.
 */
class TerminalSession(
    private val ws: Workspace,
    private val engine: PythonEngine,
    private val scope: CoroutineScope,
    private val onOpenFile: (String) -> Unit,
    private val onPlots: (List<ByteArray>) -> Unit,
) : InputSource {

    val buffer = ConsoleBuffer(200_000)

    var text by mutableStateOf(AnnotatedString(""))
        private set
    var busy by mutableStateOf(false)
        private set
    var replMode by mutableStateOf(false)
        private set
    var prompt by mutableStateOf("$ ")
        private set

    private var cwd: File = ws.root
    private var replMore = false
    private val history = ArrayList<String>()
    private var historyPos = 0

    @Volatile private var proc: Process? = null
    @Volatile private var procPid: Int? = null
    @Volatile private var procInput: OutputStreamWriter? = null
    private val inputQueue = LinkedBlockingQueue<String>()

    init {
        buffer.append(
            "PyPocket terminal · type 'help' for commands\n" +
                "python file.py · python (console) · ls · cd · mkdir · cat · code file\n\n",
            ConsoleBuffer.INFO,
        )
        updatePrompt()
        scope.launch {
            var seen = -1L
            while (isActive) {
                val v = buffer.version
                if (v != seen) {
                    seen = v
                    text = buffer.toAnnotated()
                }
                delay(90)
            }
        }
    }

    /** The workspace moved (private <-> shared storage): start over at its root. */
    fun resetToRoot() {
        cwd = ws.root
        updatePrompt()
    }

    private fun updatePrompt() {
        prompt = when {
            replMode -> if (replMore) "... " else ">>> "
            else -> {
                val rel = ws.relative(cwd)
                val where = when (rel) {
                    null -> cwd.absolutePath
                    "" -> "~"
                    else -> "~/$rel"
                }
                "$where $ "
            }
        }
    }

    // ---------------------------------------------------------------------
    // History (↑ / ↓ buttons)
    // ---------------------------------------------------------------------
    fun historyPrev(): String? {
        if (history.isEmpty()) return null
        historyPos = (historyPos - 1).coerceAtLeast(0)
        return history[historyPos]
    }

    fun historyNext(): String {
        if (history.isEmpty()) return ""
        historyPos = (historyPos + 1).coerceAtMost(history.size)
        return if (historyPos == history.size) "" else history[historyPos]
    }

    // ---------------------------------------------------------------------
    // Input
    // ---------------------------------------------------------------------
    fun submit(line: String) {
        if (busy) {
            // A program is running and reading the keyboard.
            buffer.append(line + "\n", ConsoleBuffer.PROMPT)
            val w = procInput
            if (w != null) {
                scope.launch(Dispatchers.IO) {
                    runCatching { w.write(line + "\n"); w.flush() }
                }
            } else {
                inputQueue.put(line)
            }
            return
        }
        if (line.isNotBlank() && history.lastOrNull() != line) history.add(line)
        historyPos = history.size
        buffer.append(prompt + line + "\n", ConsoleBuffer.PROMPT)
        if (replMode) replLine(line) else command(line.trim())
    }

    /** Ctrl+C: stop whatever is running. */
    fun interrupt() {
        val p = proc
        when {
            p != null -> {
                val pid = procPid
                scope.launch(Dispatchers.IO) {
                    // The command runs in its own process group (setsid), so killing
                    // the group also stops children like `sleep` or `find`.
                    if (pid != null) runCatching {
                        Runtime.getRuntime().exec(arrayOf("kill", "-9", "--", "-$pid")).waitFor()
                    }
                    p.destroy()
                    if (!p.waitFor(800, TimeUnit.MILLISECONDS)) p.destroyForcibly()
                }
                buffer.append("^C\n", ConsoleBuffer.ERROR)
            }
            busy -> {
                inputQueue.put(STOP)
                scope.launch { engine.stop() }
                buffer.append("^C\n", ConsoleBuffer.ERROR)
            }
            replMode && replMore -> {
                // Abandon the half-typed block by starting a fresh console line.
                replMore = false
                updatePrompt()
                buffer.append("KeyboardInterrupt\n", ConsoleBuffer.ERROR)
            }
            else -> buffer.append("^C\n", ConsoleBuffer.INFO)
        }
    }

    fun clear() = buffer.clear()

    /** Runs [line] as if typed, from the workspace root (e.g. "Run tests"). */
    fun runAtRoot(line: String) {
        if (busy) {
            buffer.append("Busy: press ^C first\n", ConsoleBuffer.ERROR); return
        }
        if (replMode) {
            replMode = false
            replMore = false
        }
        cwd = ws.root
        updatePrompt()
        submit(line)
    }

    /**
     * VS Code's "Run Selection/Line in Python Terminal": runs [code] in the
     * >>> console (entering it if needed), so variables stay for later lines.
     */
    fun runInConsole(code: String, dir: File) {
        if (busy) {
            buffer.append("Busy: press ^C first\n", ConsoleBuffer.ERROR); return
        }
        if (!replMode) {
            replMode = true
            replMore = false
            buffer.append("Python console (selection runs here; exit() to leave)\n", ConsoleBuffer.INFO)
        }
        updatePrompt()
        val shown = code.lines().mapIndexed { i, l -> (if (i == 0) ">>> " else "... ") + l }.joinToString("\n")
        buffer.append(shown + "\n", ConsoleBuffer.PROMPT)
        busy = true
        inputQueue.clear()
        scope.launch {
            val imgs = engine.replExec(code, dir.absolutePath, buffer, this@TerminalSession)
            busy = false
            if (imgs == null) buffer.append("Python is busy with another run. Stop it first.\n", ConsoleBuffer.ERROR)
            else if (imgs.isNotEmpty()) {
                onPlots(imgs)
                buffer.append("[${imgs.size} plot(s) → Output tab]\n", ConsoleBuffer.INFO)
            }
            updatePrompt()
        }
    }

    /** Called by Python's input() on the script thread: wait for the user to type a line. */
    override fun readLine(): String? {
        val line = inputQueue.take()
        return if (line == STOP) null else line
    }

    // ---------------------------------------------------------------------
    // Commands
    // ---------------------------------------------------------------------
    private fun command(line: String) {
        if (line.isEmpty()) return
        val args = splitArgs(line)
        val cmd = args.firstOrNull() ?: return
        when (cmd) {
            "clear", "cls" -> buffer.clear()
            "help" -> buffer.append(HELP, ConsoleBuffer.INFO)
            "python", "python3", "py" -> python(args.drop(1))
            "pytest" -> python(listOf("-m", "pytest") + args.drop(1))
            "pip", "pip3" -> pip(args.drop(1))
            "code", "open", "edit" -> openInEditor(args.drop(1))
            "exit" -> buffer.append("(this terminal stays open; switch tabs to leave)\n", ConsoleBuffer.INFO)
            else -> shell(line)
        }
    }

    private fun openInEditor(args: List<String>) {
        if (args.isEmpty()) {
            buffer.append("usage: code <file>\n", ConsoleBuffer.ERROR); return
        }
        for (a in args) {
            val f = File(cwd, a).let { if (File(a).isAbsolute) File(a) else it }
            val rel = ws.relative(f)
            if (rel == null || rel.isEmpty()) {
                buffer.append("code: $a is outside the workspace\n", ConsoleBuffer.ERROR); continue
            }
            if (f.isDirectory) {
                buffer.append("code: $a is a folder\n", ConsoleBuffer.ERROR); continue
            }
            if (!f.exists()) {
                f.parentFile?.mkdirs()
                f.writeText("")
                ws.emit(WorkspaceEvent.Changed(rel))
            }
            onOpenFile(rel)
        }
    }

    private fun pip(args: List<String>) {
        when (args.firstOrNull()) {
            "list", "freeze" -> scope.launch { buffer.append(engine.pipList(), ConsoleBuffer.NORMAL) }
            else -> buffer.append(
                "pip can't install packages inside an Android app: libraries are\n" +
                    "built into the APK (numpy, pandas, scikit-learn, matplotlib, requests).\n" +
                    "Add more in app/build.gradle.kts → chaquopy { pip { install(\"…\") } }\n" +
                    "and rebuild. 'pip list' shows what's installed.\n",
                ConsoleBuffer.INFO,
            )
        }
    }

    private fun python(args: List<String>) {
        if (!engine.isReady) {
            buffer.append("Python is still starting, try again in a moment.\n", ConsoleBuffer.ERROR); return
        }
        when {
            args.isEmpty() -> {
                replMode = true
                replMore = false
                updatePrompt()
                buffer.append(
                    "Python 3.10 console (numpy, pandas, sklearn, matplotlib available)\n" +
                        "Type exit() to leave. Variables are kept until you leave.\n",
                    ConsoleBuffer.INFO,
                )
            }
            args[0] == "-c" -> {
                val code = args.getOrNull(1) ?: run {
                    buffer.append("python -c needs code, e.g. python -c \"print(1+1)\"\n", ConsoleBuffer.ERROR); return
                }
                runPython(code, File(cwd, "<string>").absolutePath, args.drop(2))
            }
            args[0] == "-m" -> {
                val mod = args.getOrNull(1) ?: run {
                    buffer.append("python -m needs a module, e.g. python -m pytest\n", ConsoleBuffer.ERROR); return
                }
                runPython("", File(cwd, mod).absolutePath, args.drop(2), module = mod)
            }
            args[0] == "--version" || args[0] == "-V" -> buffer.append("Python 3.10 (Chaquopy)\n", ConsoleBuffer.NORMAL)
            else -> {
                val f = File(args[0]).let { if (it.isAbsolute) it else File(cwd, args[0]) }
                if (!f.isFile) {
                    buffer.append("python: can't open file '${args[0]}': no such file\n", ConsoleBuffer.ERROR); return
                }
                val code = runCatching { f.readText() }.getOrElse {
                    buffer.append("python: can't read ${args[0]}: ${it.message}\n", ConsoleBuffer.ERROR); return
                }
                runPython(code, f.absolutePath, args.drop(1), workDir = f.parentFile ?: cwd)
            }
        }
    }

    private fun runPython(
        code: String, filePath: String, argv: List<String>, workDir: File = cwd, module: String? = null,
    ) {
        inputQueue.clear()
        busy = true
        scope.launch {
            val req = RunRequest(
                code = code, filePath = filePath, workDir = workDir.absolutePath,
                root = ws.root.absolutePath, argv = argv, reader = this@TerminalSession,
                module = module,
            )
            val result = engine.run(req, buffer)
            busy = false
            if (result == null) {
                buffer.append("Python is busy with another run (the ▶ Run button). Stop it first.\n", ConsoleBuffer.ERROR)
                return@launch
            }
            result.crash?.let { buffer.append("[PyPocket internal error] $it\n", ConsoleBuffer.ERROR) }
            if (result.images.isNotEmpty()) {
                onPlots(result.images)
                buffer.append("[${result.images.size} plot(s) → Output tab]\n", ConsoleBuffer.INFO)
            }
            if (!result.ok) {
                buffer.append(
                    String.format(Locale.US, "[exit 1 · %.2fs]\n", result.elapsedSeconds),
                    ConsoleBuffer.INFO,
                )
            }
            ws.emit(WorkspaceEvent.Changed(null)) // the script may have written files
        }
    }

    private fun replLine(line: String) {
        busy = true
        inputQueue.clear()
        scope.launch {
            val r = engine.replPush(line, cwd.absolutePath, buffer, this@TerminalSession)
            busy = false
            when {
                r == null -> buffer.append("Python is busy with another run. Stop it first.\n", ConsoleBuffer.ERROR)
                r.first == null -> {
                    replMode = false
                    replMore = false
                    engine.replReset()
                    buffer.append("(left the Python console)\n", ConsoleBuffer.INFO)
                }
                else -> {
                    replMore = r.first == true
                    if (r.second.isNotEmpty()) {
                        onPlots(r.second)
                        buffer.append("[${r.second.size} plot(s) → Output tab]\n", ConsoleBuffer.INFO)
                    }
                }
            }
            updatePrompt()
        }
    }

    private fun shell(line: String) {
        busy = true
        scope.launch {
            val exit = withContext(Dispatchers.IO) { runShell(line) }
            proc = null
            procInput = null
            busy = false
            if (exit != 0 && exit != null) buffer.append("[exit $exit]\n", ConsoleBuffer.INFO)
            updatePrompt()
            ws.emit(WorkspaceEvent.Changed(null))
        }
    }

    /** Blocking: runs one command line, streams its output, returns the exit code. */
    private fun runShell(line: String): Int? {
        if (!cwd.isDirectory) cwd = ws.root
        val script = "printf '\\036PPPID:%s\\036' \"\$\$\"\n" + line +
            "\n__pp=\$?; printf '\\036PPDONE:%s:%s\\036\\n' \"\$__pp\" \"\$PWD\"; exit \$__pp\n"
        val cmd = if (File("/system/bin/setsid").exists()) {
            listOf("/system/bin/setsid", "/system/bin/sh", "-c", script)
        } else {
            listOf("/system/bin/sh", "-c", script)
        }
        val pb = ProcessBuilder(cmd)
            .directory(cwd)
            .redirectErrorStream(true)
        pb.environment().apply {
            put("HOME", ws.root.absolutePath)
            put("PYPOCKET", ws.root.absolutePath)
            put("TERM", "dumb")
            put("PWD", cwd.absolutePath)
        }
        val p = try {
            pb.start()
        } catch (e: Exception) {
            buffer.append("sh: ${e.message}\n", ConsoleBuffer.ERROR)
            return null
        }
        proc = p
        procInput = OutputStreamWriter(p.outputStream)
        val reader = InputStreamReader(p.inputStream, Charsets.UTF_8)
        val chunk = CharArray(4096)
        val pending = StringBuilder()
        while (true) {
            val n = try { reader.read(chunk) } catch (e: Exception) { -1 }
            if (n < 0) break
            pending.append(chunk, 0, n)
            drainMarkers(pending, final = false)
        }
        drainMarkers(pending, final = true)
        val code = runCatching { p.waitFor() }.getOrNull()
        procPid = null
        return code
    }

    /**
     * Writes text to the screen, picking out the invisible markers the wrapper
     * script prints: "\u001EPPPID:123\u001E" and "\u001EPPDONE:code:dir\u001E".
     */
    private fun drainMarkers(pending: StringBuilder, final: Boolean) {
        while (true) {
            val start = pending.indexOf(MARK)
            if (start < 0) {
                // Keep a possible half-received marker at the end for the next read.
                val keep = if (final) 0 else partialMarkerSuffix(pending)
                buffer.append(pending.substring(0, pending.length - keep), ConsoleBuffer.NORMAL)
                pending.delete(0, pending.length - keep)
                return
            }
            buffer.append(pending.substring(0, start), ConsoleBuffer.NORMAL)
            val end = pending.indexOf(MARK_END, start + MARK.length)
            if (end < 0) {
                if (final) pending.setLength(0) else pending.delete(0, start)
                return
            }
            val body = pending.substring(start + MARK.length, end)
            when {
                body.startsWith("PID:") -> procPid = body.removePrefix("PID:").trim().toIntOrNull()
                body.startsWith("DONE:") -> {
                    val dir = body.removePrefix("DONE:").substringAfter(':', "")
                    if (dir.isNotEmpty()) File(dir).takeIf { it.isDirectory }?.let { cwd = it }
                }
            }
            var cut = end + MARK_END.length
            if (cut < pending.length && pending[cut] == '\n') cut++
            pending.delete(0, cut)
        }
    }

    private fun partialMarkerSuffix(s: StringBuilder): Int {
        for (k in minOf(MARK.length - 1, s.length) downTo 1) {
            if (s.substring(s.length - k) == MARK.substring(0, k)) return k
        }
        return 0
    }

    companion object {
        private const val MARK = "\u001EPP"
        private const val MARK_END = "\u001E"
        private const val STOP = "\u0000__pypocket_stop__"

        val HELP = """
            |Shell (Android toybox): ls, cd, pwd, mkdir -p, cat, cp, mv, rm -r, touch,
            |  echo, grep, find, head, tail, wc, du, date …   (~ = workspace root)
            |python file.py [args]   run a script (input() reads from this terminal)
            |python -c "code"        run one line of code
            |python -m module        run a module: python -m pytest, -m unittest, -m json.tool
            |pytest                  run your tests (test_*.py files)
            |python                  interactive >>> console, exit() to leave
            |pip list                installed libraries
            |code file.py            open (or create) a file in the editor
            |clear                   clear the screen
            |Buttons: ↑ ↓ history · ^C stop the running command
            |
        """.trimMargin()

        /** Splits a command line like a shell: spaces separate, quotes group, \ escapes. */
        fun splitArgs(line: String): List<String> {
            val out = ArrayList<String>()
            val cur = StringBuilder()
            var quote: Char? = null
            var inToken = false
            var i = 0
            while (i < line.length) {
                val c = line[i]
                when {
                    quote != null && c == quote -> quote = null
                    quote == null && (c == '"' || c == '\'') -> { quote = c; inToken = true }
                    c == '\\' && quote != '\'' && i + 1 < line.length -> { cur.append(line[i + 1]); i++; inToken = true }
                    quote == null && c.isWhitespace() -> {
                        if (inToken) { out.add(cur.toString()); cur.setLength(0); inToken = false }
                    }
                    else -> { cur.append(c); inToken = true }
                }
                i++
            }
            if (inToken) out.add(cur.toString())
            return out
        }
    }
}
