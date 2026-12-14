package com.pypocket.ide

import android.app.Application
import android.content.Context
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.type
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.style.TextDecoration
import com.pypocket.ide.ui.IdeColors
import com.pypocket.ide.ui.Mark
import org.json.JSONArray
import java.io.File
import java.util.concurrent.LinkedBlockingQueue
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.pypocket.ide.ui.EditorLogic
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

/** Per-open-file editor state, kept while the file's tab is open. */
private class DocState(
    var value: TextFieldValue,
    val undo: ArrayDeque<TextFieldValue> = ArrayDeque(),
    val redo: ArrayDeque<TextFieldValue> = ArrayDeque(),
)

/** A variable shown in the Debug tab. */
data class DebugVar(val name: String, val type: String, val value: String, val scope: String)

/** One frame of the call stack (absolute path). */
data class StackFrame(val file: String, val line: Int, val func: String)

/** Where the debugger is stopped. [rel] is null for files outside the workspace. */
data class DebugPause(
    val file: String, val rel: String?, val line: Int,
    val vars: List<DebugVar>, val stack: List<StackFrame>,
)

class IdeViewModel(app: Application) : AndroidViewModel(app) {

    val ws = Workspace.get(app)
    private val engine = PythonEngine.get(app)
    private val prefs = app.getSharedPreferences("pypocket", Context.MODE_PRIVATE)
    private val console = ConsoleBuffer()

    // ---- Editor state -------------------------------------------------------
    var editor by mutableStateOf(TextFieldValue(""))
        private set
    /** Workspace-relative path of the file in the editor. */
    var currentFile by mutableStateOf("")
        private set
    var dirty by mutableStateOf(false)
        private set
    var fontSize by mutableFloatStateOf(prefs.getFloat("font_size", 14f))
        private set
    var completion by mutableStateOf(Completion.EMPTY)
        private set
    var suggestionsEnabled by mutableStateOf(prefs.getBoolean("suggestions", true))
        private set
    var autoClose by mutableStateOf(prefs.getBoolean("auto_close", true))
        private set
    var lintEnabled by mutableStateOf(prefs.getBoolean("lint", true))
        private set
    var formatOnSave by mutableStateOf(prefs.getBoolean("format_on_save", false))
        private set

    // ---- Problems (live lint) -------------------------------------------------
    val problems = mutableStateListOf<Problem>()
    var problemsFile by mutableStateOf("")
        private set
    private var lintJob: Job? = null

    // ---- Popups driven by the VM ------------------------------------------------
    /** (title, text) shown in the documentation sheet. */
    var docPopup by mutableStateOf<Pair<String, String>?>(null)
    /** (title, places) shown as a clickable list: references, definitions, search hits. */
    var locationResults by mutableStateOf<Pair<String, List<CodeLocation>>?>(null)
    /** Command palette open with this initial text (">" commands, "@" symbols, ":" line, "%" search). */
    var palette by mutableStateOf<String?>(null)
    /** Rename Symbol dialog open with this current name. */
    var renameRequest by mutableStateOf<String?>(null)
    /** Incremented to ask the screen to open the explorer drawer (Ctrl+B). */
    var explorerRequests by mutableIntStateOf(0)

    // ---- Find / replace ------------------------------------------------------
    var findOpen by mutableStateOf(false)
    var replaceOpen by mutableStateOf(false)
    var findQuery by mutableStateOf("")
    var replaceText by mutableStateOf("")
    var findCase by mutableStateOf(false)
    var findRegex by mutableStateOf(false)
    var findWord by mutableStateOf(false)

    // ---- Breakpoints + debugger ----------------------------------------------
    /** Workspace-relative path -> breakpoint lines. */
    var breakpoints by mutableStateOf<Map<String, Set<Int>>>(emptyMap())
        private set
    var debugging by mutableStateOf(false)
        private set
    var paused by mutableStateOf<DebugPause?>(null)
        private set
    val debugLog = mutableStateListOf<String>()
    private val debugCommands = LinkedBlockingQueue<String>()

    /** Editor tabs, like VS Code's open editors. */
    val openTabs = mutableStateListOf<String>()
    private val docs = HashMap<String, DocState>()

    val isPython: Boolean get() = currentFile.endsWith(".py")

    // ---- Explorer -----------------------------------------------------------
    val tree = mutableStateListOf<FileNode>()
    var expanded by mutableStateOf(prefs.getStringSet("expanded", emptySet())!!.toSet())
        private set
    var workspaceLabel by mutableStateOf(ws.rootLabel)
        private set

    // ---- Run / output state -------------------------------------------------
    var consoleText by mutableStateOf(AnnotatedString(""))
        private set
    val plots = mutableStateListOf<ImageBitmap>()
    var running by mutableStateOf(false)
        private set
    var pythonReady by mutableStateOf(false)
        private set
    var status by mutableStateOf("Starting Python… (first launch unpacks libraries)")
        private set
    var errorLine by mutableStateOf<Int?>(null)
        private set
    /** The file the last error belongs to (Go to line opens it). */
    private var errorFile: String? = null
    var stdinText by mutableStateOf("")

    // ---- Terminal -----------------------------------------------------------
    val terminal = TerminalSession(
        ws, engine, viewModelScope,
        onOpenFile = { path -> openFile(path) },
        onPlots = { pngs -> showPlots(pngs, replace = true) },
    )

    // ---- Misc UI ------------------------------------------------------------
    var selectedTab by mutableIntStateOf(0)
    var message by mutableStateOf<String?>(null)

    // ---- Undo / redo (stacks belong to the current DocState) -----------------
    private var lastSnapshotAt = 0L
    var canUndo by mutableStateOf(false)
        private set
    var canRedo by mutableStateOf(false)
        private set

    private var completionJob: Job? = null

    init {
        breakpoints = loadBreakpoints()
        ws.installStarters()
        if (prefs.getBoolean("shared_workspace", false) && !ws.canUseShared()) {
            message = "All-files access was removed, using app storage"
        }
        refreshTree()

        // Re-open the tabs from last time.
        val saved = prefs.getString("open_tabs", null)?.split('\n')?.filter { it.isNotBlank() && isFile(it) }
            ?: emptyList()
        openTabs.addAll(saved.distinct())
        val last = prefs.getString("last_file", null)?.takeIf { isFile(it) }
        val first = last ?: openTabs.firstOrNull() ?: firstPythonFile()
        if (first != null) openFile(first) else newFile("", "main.py")

        viewModelScope.launch {
            ws.events.collect { e ->
                when (e) {
                    is WorkspaceEvent.Changed -> onDiskChanged()
                    is WorkspaceEvent.Open -> {
                        openFile(e.path)
                        message = "Opened ${Workspace.nameOf(e.path)} (from Termux)"
                    }
                }
            }
        }

        viewModelScope.launch {
            try {
                engine.start()
                pythonReady = true
                scheduleLint(0)
                status = "Loading numpy, pandas, matplotlib, scikit-learn…"
                val ready = engine.warmup()
                if (!running) status = ready
                engine.warmupCompleter()
            } catch (t: Throwable) {
                status = "Python failed to start: ${t.message}"
            }
        }

        if (prefs.getBoolean("server_on", false)) {
            runCatching { ServerService.start(app) }
        }
    }

    private fun isFile(path: String) = runCatching { ws.resolve(path).isFile }.getOrDefault(false)

    private fun firstPythonFile(): String? =
        ws.listRecursive().map { it.first }.filter { it.endsWith(".py") }.minOrNull()

    // =========================================================================
    // Editing
    // =========================================================================
    fun onEditorChange(incoming: TextFieldValue) {
        val processed = if (isPython) EditorLogic.process(editor, incoming, autoClose) else incoming
        applyEdit(processed)
    }

    /** Programmatic edits (symbol bar, suggestions) go through the same path. */
    private fun applyEdit(newValue: TextFieldValue) {
        val textChanged = newValue.text != editor.text
        val cursorMoved = newValue.selection != editor.selection
        if (textChanged) {
            recordUndo(editor)
            dirty = true
            errorLine = null
        }
        editor = newValue
        if (textChanged) scheduleLint()
        when {
            textChanged -> scheduleCompletion()
            cursorMoved -> {
                completionJob?.cancel()
                completion = Completion.EMPTY
            }
        }
    }

    fun insertSymbol(symbol: String) {
        when (symbol) {
            "ACTIONS" -> { palette = ">"; return }
            "DOCS" -> { showDocs(); return }
        }
        val v = when (symbol) {
            "TAB" -> EditorLogic.insert(editor, EditorLogic.INDENT)
            "DEDENT" -> EditorLogic.dedent(editor)
            "LEFT" -> EditorLogic.moveCursor(editor, -1)
            "RIGHT" -> EditorLogic.moveCursor(editor, 1)
            else -> EditorLogic.insert(editor, symbol)
        }
        applyEdit(v)
    }

    fun pickSuggestion(s: Suggestion) {
        if (s.type == "snippet") {
            applyEdit(EditorLogic.applySnippet(editor, s.insert))
            completion = Completion.EMPTY
            return
        }
        val addParen = s.type == "function" || s.type == "class"
        val v = EditorLogic.applySuggestion(editor, s.insert, addParen)
        // With auto-close on, "print(" becomes "print(|)".
        val needClose = addParen && autoClose && v.text.getOrNull(v.selection.start - 1) == '(' &&
            v.text.getOrNull(v.selection.start) != ')'
        val closed = if (needClose) {
            val t = v.text.substring(0, v.selection.start) + ")" + v.text.substring(v.selection.start)
            TextFieldValue(t, TextRange(v.selection.start))
        } else v
        applyEdit(closed)
    }

    fun toggleSuggestions() {
        suggestionsEnabled = !suggestionsEnabled
        prefs.edit().putBoolean("suggestions", suggestionsEnabled).apply()
        if (!suggestionsEnabled) completion = Completion.EMPTY
        message = if (suggestionsEnabled) "Code suggestions on" else "Code suggestions off"
    }

    /** Ctrl+Space: show suggestions now. */
    fun triggerSuggest() = scheduleCompletion(force = true)

    private fun scheduleCompletion(force: Boolean = false) {
        completionJob?.cancel()
        val snapshot = editor
        val sel = snapshot.selection
        val prev = if (sel.collapsed && sel.start > 0) snapshot.text[sel.start - 1] else null
        val worthAsking = force || (prev != null &&
            (prev.isLetterOrDigit() || prev == '_' || prev == '.' || prev == '(' || prev == ','))
        if ((!suggestionsEnabled && !force) || !pythonReady || !worthAsking || !isPython) {
            completion = Completion.EMPTY
            return
        }
        completionJob = viewModelScope.launch {
            delay(if (force) 0L else 180L) // debounce: only ask once the user pauses typing
            val (line, col) = EditorLogic.lineAndColumn(snapshot)
            val path = runCatching { ws.resolve(currentFile).absolutePath }.getOrNull()
            val result = engine.complete(snapshot.text, line, col, path, ws.root.absolutePath)
            if (editor.text == snapshot.text && editor.selection == snapshot.selection) {
                completion = result
            }
        }
    }

    private val doc: DocState
        get() = docs.getOrPut(currentFile) { DocState(editor) }

    private fun recordUndo(previous: TextFieldValue) {
        val now = System.currentTimeMillis()
        val d = doc
        // Group keystrokes typed in quick succession into one undo step.
        if (d.undo.isEmpty() || now - lastSnapshotAt > 700) {
            d.undo.addLast(previous)
            if (d.undo.size > 300) d.undo.removeFirst()
        }
        lastSnapshotAt = now
        d.redo.clear()
        updateUndoFlags()
    }

    fun undo() {
        val d = doc
        val prev = d.undo.removeLastOrNull() ?: return
        d.redo.addLast(editor)
        editor = prev
        dirty = true
        scheduleLint()
        lastSnapshotAt = 0
        completion = Completion.EMPTY
        updateUndoFlags()
    }

    fun redo() {
        val d = doc
        val next = d.redo.removeLastOrNull() ?: return
        d.undo.addLast(editor)
        editor = next
        dirty = true
        scheduleLint()
        lastSnapshotAt = 0
        completion = Completion.EMPTY
        updateUndoFlags()
    }

    private fun updateUndoFlags() {
        val d = docs[currentFile]
        canUndo = d?.undo?.isNotEmpty() == true
        canRedo = d?.redo?.isNotEmpty() == true
    }

    fun changeFontSize(delta: Float) {
        fontSize = (fontSize + delta).coerceIn(9f, 26f)
        prefs.edit().putFloat("font_size", fontSize).apply()
    }

    fun goToLine(line: Int) {
        errorFile?.let { if (it != currentFile && isFile(it)) openFile(it) }
        editor = editor.copy(selection = EditorLogic.lineRange(editor.text, line), composition = null)
        selectedTab = 0
    }

    // =========================================================================
    // Running code
    // =========================================================================
    fun runOrStop() = if (running) stop() else run()

    /** F5: start debugging, or continue when paused. */
    fun debugOrContinue() {
        when {
            paused != null -> debugStep("continue")
            running -> message = "Already running"
            else -> run(debug = true)
        }
    }

    private fun run(debug: Boolean = false) {
        if (!pythonReady) {
            message = "Python is still starting, try again in a moment"
            return
        }
        if (!isPython) {
            message = "Only .py files can run. Open a Python file first."
            return
        }
        if (engine.busy) {
            message = "Python is busy (a terminal command is running). Press ^C there first."
            return
        }
        save(silent = true)
        console.clear()
        consoleText = AnnotatedString("")
        plots.clear()
        errorLine = null
        completion = Completion.EMPTY
        running = true
        debugging = debug
        paused = null
        debugCommands.clear()
        if (debug) debugLog.clear()
        selectedTab = if (debug) 4 else 1
        val name = Workspace.nameOf(currentFile)
        status = if (debug) "Debugging $name…" else "Running $name…"
        val file = ws.resolve(currentFile)
        errorFile = currentFile
        val req = RunRequest(
            code = editor.text,
            filePath = file.absolutePath,
            workDir = (file.parentFile ?: ws.root).absolutePath,
            root = ws.root.absolutePath,
            stdinText = stdinText,
            debug = if (debug) debugCtl else null,
            breakpoints = breakpoints.flatMap { (rel, lines) ->
                val abs = runCatching { ws.resolve(rel).absolutePath }.getOrNull()
                if (abs == null) emptyList() else lines.map { "$abs:$it" }
            },
        )
        if (debug && breakpoints.values.all { it.isEmpty() }) {
            message = "No breakpoints: tap a line number to add one (or put breakpoint() in your code)"
        }

        viewModelScope.launch {
            // Refresh the console view ~8×/s while the script streams output.
            val ticker = launch {
                var seen = -1L
                while (isActive) {
                    val v = console.version
                    if (v != seen) {
                        seen = v
                        consoleText = console.toAnnotated()
                    }
                    delay(120)
                }
            }
            val result = engine.run(req, console)
            ticker.cancel()
            if (result == null) {
                running = false
                debugging = false
                status = "Python is busy"
                message = "Python is busy with a terminal command. Press ^C in the Terminal tab."
                return@launch
            }
            result.crash?.let { console.write("\n[PyPocket internal error] $it\n", true) }
            val bitmaps = decode(result.images)
            plots.addAll(bitmaps)
            consoleText = if (console.isEmpty() && bitmaps.isEmpty() && result.ok) {
                AnnotatedString("(no output)")
            } else {
                console.toAnnotated()
            }
            errorLine = result.errorLine
            running = false
            debugging = false
            paused = null
            val secs = String.format(Locale.US, "%.2fs", result.elapsedSeconds)
            status = when {
                result.ok -> "✓ Finished in $secs" + if (bitmaps.isNotEmpty()) " · ${bitmaps.size} plot(s)" else ""
                result.errorLine != null -> "✗ Error on line ${result.errorLine} ($secs)"
                else -> "✗ Stopped with an error ($secs)"
            }
            refreshTree() // the script may have created files
        }
    }

    private suspend fun decode(images: List<ByteArray>): List<ImageBitmap> =
        withContext(Dispatchers.Default) {
            images.mapNotNull { bytes -> BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() }
        }

    /** Plots made from the terminal go to the Output tab too. */
    private fun showPlots(pngs: List<ByteArray>, replace: Boolean) {
        viewModelScope.launch {
            val bmps = decode(pngs)
            if (replace) plots.clear()
            plots.addAll(bmps)
        }
    }

    private fun stop() {
        if (paused != null) {
            debugStep("stop")
            return
        }
        status = "Stopping…"
        viewModelScope.launch {
            if (!engine.stop() && running) {
                message = "Couldn't interrupt the script. Close and reopen the app to stop it."
            } else {
                delay(3000)
                if (running) status = "Stopping… (waiting for a long numpy/sleep call to return)"
            }
        }
    }

    fun clearOutput() {
        console.clear()
        consoleText = AnnotatedString("")
        plots.clear()
    }

    // =========================================================================
    // Explorer
    // =========================================================================
    fun refreshTree() {
        val nodes = runCatching { ws.tree(expanded) }.getOrDefault(emptyList())
        tree.clear()
        tree.addAll(nodes)
    }

    fun toggleFolder(path: String) {
        expanded = if (path in expanded) expanded - path else expanded + path
        prefs.edit().putStringSet("expanded", expanded).apply()
        refreshTree()
    }

    fun collapseAll() {
        expanded = emptySet()
        prefs.edit().putStringSet("expanded", expanded).apply()
        refreshTree()
    }

    private fun expandTo(path: String) {
        val parts = Workspace.parentOf(path).split('/').filter { it.isNotEmpty() }
        var acc = ""
        val add = HashSet<String>()
        for (p in parts) {
            acc = if (acc.isEmpty()) p else "$acc/$p"
            add += acc
        }
        if (!expanded.containsAll(add)) {
            expanded = expanded + add
            prefs.edit().putStringSet("expanded", expanded).apply()
        }
    }

    /** Files changed on disk (Termux, terminal, a script): refresh tree and clean tabs. */
    private fun onDiskChanged() {
        refreshTree()
        // Tabs whose file disappeared are closed.
        for (t in openTabs.toList()) if (!isFile(t) && !(t == currentFile && dirty)) closeTab(t, persist = false)
        // Reload the open file if it changed outside and has no unsaved edits.
        if (currentFile.isNotEmpty() && !dirty && isFile(currentFile)) {
            val disk = runCatching { ws.read(currentFile) }.getOrNull()
            if (disk != null && disk != editor.text) {
                val cursor = editor.selection.start.coerceAtMost(disk.length)
                recordUndo(editor)
                editor = TextFieldValue(disk, TextRange(cursor))
                scheduleLint()
                message = "${Workspace.nameOf(currentFile)} was changed outside the editor: reloaded"
            }
        }
        // Background tabs re-read the disk when shown.
        docs.keys.filter { it != currentFile }.forEach { docs.remove(it) }
    }

    // =========================================================================
    // Tabs + files
    // =========================================================================
    private fun persistTabs() {
        prefs.edit()
            .putString("open_tabs", openTabs.joinToString("\n"))
            .putString("last_file", currentFile)
            .apply()
    }

    private fun loadInto(path: String) {
        val d = docs[path]
        editor = d?.value ?: TextFieldValue(ws.read(path))
        if (d == null) docs[path] = DocState(editor)
        currentFile = path
        dirty = false
        errorLine = if (path == errorFile) errorLine else null
        completion = Completion.EMPTY
        lastSnapshotAt = 0
        updateUndoFlags()
        if (problemsFile != path) problems.clear()
        scheduleLint(150)
    }

    fun openFile(path: String) {
        val p = Workspace.normalize(path)
        if (!isFile(p)) {
            message = "Can't open $p"
            return
        }
        selectedTab = 0
        if (p == currentFile) return
        if (looksBinary(p)) {
            message = "${Workspace.nameOf(p)} isn't a text file"
            return
        }
        save(silent = true)
        docs[currentFile]?.value = editor
        runCatching { loadInto(p) }.onFailure {
            message = "Could not open $p"
            return
        }
        if (p !in openTabs) openTabs.add(p)
        expandTo(p)
        persistTabs()
    }

    private fun looksBinary(path: String): Boolean {
        val ext = path.substringAfterLast('.', "").lowercase(Locale.US)
        if (ext in setOf("png", "jpg", "jpeg", "gif", "webp", "pdf", "zip", "pkl", "joblib", "npy", "npz", "so", "apk", "mp3", "mp4")) return true
        val f = ws.resolve(path)
        if (f.length() > 3_000_000) return true
        val head = f.inputStream().use { s -> ByteArray(1024).let { b -> b.copyOf(s.read(b).coerceAtLeast(0)) } }
        return head.any { it == 0.toByte() }
    }

    fun closeTab(path: String, persist: Boolean = true) {
        val idx = openTabs.indexOf(path)
        if (idx < 0) return
        if (path == currentFile) {
            if (persist) save(silent = true)
            openTabs.removeAt(idx)
            docs.remove(path)
            val next = openTabs.getOrNull(idx.coerceAtMost(openTabs.size - 1))
            if (next != null) {
                runCatching { loadInto(next) }
            } else {
                currentFile = ""
                editor = TextFieldValue("")
                dirty = false
                updateUndoFlags()
            }
        } else {
            openTabs.removeAt(idx)
            docs.remove(path)
        }
        persistTabs()
    }

    fun save(silent: Boolean = false) {
        if (currentFile.isEmpty()) return
        // Every file is written to disk when created, so "not dirty" means saved.
        if (!dirty) {
            if (!silent) message = "Already saved"
            return
        }
        runCatching { ws.write(currentFile, editor.text) }
            .onSuccess {
                dirty = false
                if (!silent) message = "Saved ${Workspace.nameOf(currentFile)}"
            }
            .onFailure { message = "Save failed: ${it.message}" }
    }

    /** Creates [rawName] in folder [dir] ("" = root). Names may include sub-folders: "ml/train.py". */
    fun newFile(dir: String, rawName: String) {
        save(silent = true)
        val parts = Workspace.normalize(rawName).split('/')
        val sub = parts.dropLast(1).joinToString("/") { Workspace.sanitizeName(it, "") }
        val folder = listOf(Workspace.normalize(dir), sub).filter { it.isNotEmpty() }.joinToString("/")
        val name = Workspace.sanitizeName(parts.last())
        val path = ws.uniquePath(folder, name)
        val starter = if (name.endsWith(".py")) "# $name\n\n" else ""
        runCatching { ws.write(path, starter) }.onFailure {
            message = "Could not create $path: ${it.message}"
            return
        }
        expandTo(path)
        refreshTree()
        openFile(path)
        editor = editor.copy(selection = TextRange(editor.text.length))
    }

    fun newFolder(dir: String, rawName: String) {
        val clean = Workspace.normalize(rawName).split('/')
            .joinToString("/") { Workspace.sanitizeName(it, "") }
        val path = listOf(Workspace.normalize(dir), clean).filter { it.isNotEmpty() }.joinToString("/")
        if (ws.exists(path)) {
            message = "$path already exists"
            return
        }
        if (runCatching { ws.mkdir(path) }.getOrDefault(false)) {
            expanded = expanded + path
            expandTo(path)
            prefs.edit().putStringSet("expanded", expanded).apply()
            refreshTree()
            message = "Created folder $path"
        } else {
            message = "Could not create $path"
        }
    }

    /** Renames a file or folder in place (same parent folder). Open tabs follow. */
    fun rename(path: String, rawName: String) {
        val isDir = ws.isDir(path)
        val name = Workspace.sanitizeName(rawName, defaultExt = "")
        val to = listOf(Workspace.parentOf(path), name).filter { it.isNotEmpty() }.joinToString("/")
        if (to == path) return
        save(silent = true)
        docs[currentFile]?.value = editor
        if (!ws.rename(path, to)) {
            message = "Can't rename: $name already exists"
            return
        }
        fun moved(p: String): String = when {
            p == path -> to
            isDir && p.startsWith("$path/") -> to + p.removePrefix(path)
            else -> p
        }
        for (i in openTabs.indices) openTabs[i] = moved(openTabs[i])
        HashMap(docs).forEach { (k, v) -> docs.remove(k); docs[moved(k)] = v }
        currentFile = moved(currentFile)
        expanded = expanded.map { moved(it) }.toSet()
        breakpoints = breakpoints.mapKeys { (k, _) -> moved(k) }
        saveBreakpoints()
        prefs.edit().putStringSet("expanded", expanded).apply()
        persistTabs()
        refreshTree()
        message = "Renamed to $name"
    }

    fun delete(path: String) {
        val isDir = ws.isDir(path)
        val affected = openTabs.filter { it == path || (isDir && it.startsWith("$path/")) }
        for (t in affected) closeTab(t, persist = false)
        if (!runCatching { ws.delete(path) }.getOrDefault(false)) {
            message = "Could not delete $path"
        } else {
            message = "Deleted ${Workspace.nameOf(path)}"
        }
        refreshTree()
        if (openTabs.isEmpty() && currentFile.isEmpty()) {
            firstPythonFile()?.let { openFile(it) }
        }
    }

    fun importFile(uri: Uri, dir: String = "") {
        runCatching { ws.importFrom(uri) }
            .onSuccess { (name, text) ->
                val path = ws.uniquePath(Workspace.normalize(dir), name)
                ws.write(path, text)
                refreshTree()
                openFile(path)
                message = "Imported $name"
            }
            .onFailure { message = "Import failed: ${it.message}" }
    }

    fun restoreLessons() {
        ws.installStarters(force = true)
        refreshTree()
        message = "Starter lessons restored"
    }

    // =========================================================================
    // Workspace location + Termux connection
    // =========================================================================
    fun setSharedWorkspace(shared: Boolean) {
        save(silent = true)
        if (!ws.setShared(shared)) {
            message = "Allow \"All files access\" for PyPocket first"
            return
        }
        workspaceLabel = ws.rootLabel
        docs.clear()
        openTabs.clear()
        currentFile = ""
        editor = TextFieldValue("")
        expanded = emptySet()
        terminal.resetToRoot()
        refreshTree()
        val first = prefs.getString("last_file", null)?.takeIf { isFile(it) } ?: firstPythonFile()
        if (first != null) openFile(first) else newFile("", "main.py")
        message = if (shared) "Files now in Internal storage/PyPocket (Termux: ~/storage/shared/PyPocket)"
        else "Files now in private app storage"
    }

    val serverToken: String get() = RemoteServer.tokenFor(getApplication())

    fun setServer(on: Boolean) {
        prefs.edit().putBoolean("server_on", on).apply()
        val app = getApplication<Application>()
        if (on) ServerService.start(app) else ServerService.stop(app)
    }

    fun newServerToken(): String = RemoteServer.resetToken(getApplication())

    // =========================================================================
    // Settings
    // =========================================================================
    fun toggleAutoClose() {
        autoClose = !autoClose
        prefs.edit().putBoolean("auto_close", autoClose).apply()
    }

    fun toggleLint() {
        lintEnabled = !lintEnabled
        prefs.edit().putBoolean("lint", lintEnabled).apply()
        if (lintEnabled) scheduleLint(0) else problems.clear()
    }

    fun toggleFormatOnSave() {
        formatOnSave = !formatOnSave
        prefs.edit().putBoolean("format_on_save", formatOnSave).apply()
    }

    // =========================================================================
    // Problems (pyflakes + syntax check, like Pylance/Flake8 squiggles)
    // =========================================================================
    private fun scheduleLint(delayMs: Long = 700) {
        lintJob?.cancel()
        if (!lintEnabled || !isPython || !pythonReady) {
            if (!isPython) problems.clear()
            return
        }
        val text = editor.text
        val path = currentFile
        val abs = runCatching { ws.resolve(path).absolutePath }.getOrNull() ?: return
        lintJob = viewModelScope.launch {
            delay(delayMs)
            val r = engine.diagnostics(text, abs)
            if (currentFile == path && editor.text == text) {
                problems.clear()
                problems.addAll(r)
                problemsFile = path
            }
        }
    }

    /** line -> isError, for the gutter colours. */
    val problemLines: Map<Int, Boolean> by derivedStateOf {
        if (problemsFile != currentFile) emptyMap()
        else problems.groupBy { it.line }.mapValues { (_, ps) -> ps.any { it.isError } }
    }

    /** Underlines for problems + highlights for find matches. */
    val editorMarks: List<Mark> by derivedStateOf {
        val text = editor.text
        val out = ArrayList<Mark>()
        if (problemsFile == currentFile) {
            for (p in problems.take(200)) {
                val start = EditorLogic.offsetOf(text, p.line, p.col)
                val end = EditorLogic.offsetOf(text, p.line, p.end).coerceAtLeast(start + 1)
                out.add(Mark(start, end, if (p.isError) ERROR_STYLE else WARNING_STYLE))
            }
        }
        if (findOpen) {
            val sel = editor.selection
            for (r in findMatches.take(1000)) {
                val current = sel.min == r.first && sel.max == r.last + 1
                out.add(Mark(r.first, r.last + 1, if (current) FIND_CURRENT_STYLE else FIND_STYLE))
            }
        }
        out
    }

    fun problemCounts(): Pair<Int, Int> =
        problems.count { it.isError } to problems.count { !it.isError }

    fun goToProblem(p: Problem) {
        selectedTab = 0
        val start = EditorLogic.offsetOf(editor.text, p.line, p.col)
        val end = EditorLogic.offsetOf(editor.text, p.line, p.end).coerceAtLeast(start)
        editor = editor.copy(selection = TextRange(start, end), composition = null)
    }

    // =========================================================================
    // Language features (jedi): docs, definition, references, rename, outline
    // =========================================================================
    private fun absPath(): String? = runCatching { ws.resolve(currentFile).absolutePath }.getOrNull()

    private fun needPython(): Boolean {
        if (!isPython) {
            message = "This works in .py files"
            return false
        }
        if (!pythonReady) {
            message = "Python is still starting"
            return false
        }
        return true
    }

    /** Hover docs for the name at the cursor. */
    fun showDocs() {
        if (!needPython()) return
        val abs = absPath() ?: return
        val snap = editor
        viewModelScope.launch {
            val (l, c) = EditorLogic.lineAndColumn(snap)
            val d = engine.doc(snap.text, l, c, abs, ws.root.absolutePath)
            if (d.isNullOrBlank()) message = "No documentation for this spot"
            else docPopup = EditorLogic.wordAt(snap).ifEmpty { "Documentation" } to d
        }
    }

    /** Long-press on a suggestion: show its documentation. */
    fun suggestionDocs(s: Suggestion) {
        if (s.type == "snippet") {
            docPopup = "${s.name} · ${s.detail}" to s.insert.replace("\$0", "│")
            return
        }
        val abs = absPath() ?: return
        val snap = editor
        viewModelScope.launch {
            val (l, c) = EditorLogic.lineAndColumn(snap)
            val d = engine.completionDoc(snap.text, l, c, abs, ws.root.absolutePath, s.name)
            docPopup = s.name to (d ?: "No documentation")
        }
    }

    /** F12. */
    fun goToDefinition() {
        if (!needPython()) return
        val abs = absPath() ?: return
        val snap = editor
        viewModelScope.launch {
            val (l, c) = EditorLogic.lineAndColumn(snap)
            val res = engine.goto(snap.text, l, c, abs, ws.root.absolutePath)
            val editable = res.filter { it.path.isNotEmpty() && ws.relative(File(it.path)) != null }
            when {
                res.isEmpty() -> message = "No definition found"
                editable.size == 1 -> openAt(editable[0])
                editable.size > 1 -> locationResults = "Definitions of ${res[0].name}" to editable
                else -> docPopup = res[0].name to (
                    (res[0].doc ?: "") + "\n\n(Defined in a library: ${res[0].path.ifEmpty { "built-in" }})"
                    )
            }
        }
    }

    /** Shift+F12. */
    fun findReferences() {
        if (!needPython()) return
        val abs = absPath() ?: return
        val snap = editor
        val word = EditorLogic.wordAt(snap)
        viewModelScope.launch {
            val (l, c) = EditorLogic.lineAndColumn(snap)
            val refs = engine.references(snap.text, l, c, abs, ws.root.absolutePath)
            if (refs.isEmpty()) message = "No references found"
            else locationResults = "${refs.size} reference(s) to $word" to refs
        }
    }

    /** Opens a definition / reference / search hit and selects it. */
    fun openAt(loc: CodeLocation) {
        val rel = ws.relative(File(loc.path))
        if (rel == null || rel.isEmpty()) {
            docPopup = loc.name to (loc.doc ?: loc.path)
            return
        }
        if (rel != currentFile) openFile(rel)
        if (rel != currentFile) return
        selectedTab = 0
        val start = EditorLogic.offsetOf(editor.text, loc.line, loc.col)
        val wantEnd = start + loc.name.length
        val end = if (wantEnd <= editor.text.length && editor.text.substring(start, wantEnd) == loc.name) wantEnd else start
        editor = editor.copy(selection = TextRange(start, end), composition = null)
    }

    /** F2: ask for the new name. */
    fun askRename() {
        if (!needPython()) return
        val w = EditorLogic.wordAt(editor)
        if (w.isEmpty() || w.first().isDigit()) {
            message = "Put the cursor on a name first"
            return
        }
        renameRequest = w
    }

    fun renameSymbol(newName: String) {
        renameRequest = null
        if (!needPython()) return
        save(silent = true)
        val abs = absPath() ?: return
        val snap = editor
        viewModelScope.launch {
            val (l, c) = EditorLogic.lineAndColumn(snap)
            val (files, err) = engine.rename(snap.text, l, c, abs, ws.root.absolutePath, newName.trim())
            if (err != null) {
                message = err
                return@launch
            }
            var n = 0
            for ((path, text) in files) {
                if (path == abs) {
                    val cursor = editor.selection.start.coerceAtMost(text.length)
                    recordUndo(editor)
                    editor = TextFieldValue(text, TextRange(cursor))
                    dirty = true
                    save(silent = true)
                    n++
                } else {
                    val rel = ws.relative(File(path)) ?: continue
                    runCatching { ws.write(rel, text) }.onSuccess { n++ }
                }
            }
            onDiskChanged()
            scheduleLint(0)
            message = "Renamed to ${newName.trim()} in $n file(s)"
        }
    }

    /** Shift+Alt+F. */
    fun formatDocument(thenSave: Boolean = false) {
        if (!needPython()) return
        val snap = editor
        viewModelScope.launch {
            val f = engine.formatCode(snap.text)
            when {
                f == null -> message = "Formatter (autopep8) isn't available"
                editor.text != snap.text -> Unit // user kept typing; skip
                f == snap.text -> if (!thenSave) message = "Already formatted"
                else -> {
                    val line = EditorLogic.lineAndColumn(snap).first
                    val r = EditorLogic.lineRange(f, line)
                    applyEdit(TextFieldValue(f, TextRange(r.min)))
                    if (!thenSave) message = "Formatted"
                }
            }
            if (thenSave) save()
        }
    }

    /** Ctrl+S: format first when "Format on save" is on. */
    fun saveCommand() {
        if (formatOnSave && isPython && pythonReady) formatDocument(thenSave = true) else save()
    }

    /** Outline of the current file (for "@" in the command palette). */
    suspend fun symbols(): List<CodeSymbol> {
        if (!isPython || !pythonReady) return emptyList()
        val abs = absPath() ?: return emptyList()
        return engine.outline(editor.text, abs, ws.root.absolutePath)
    }

    fun goToSymbol(sym: CodeSymbol) {
        selectedTab = 0
        val start = EditorLogic.offsetOf(editor.text, sym.line, sym.col)
        val end = (start + sym.name.length).coerceAtMost(editor.text.length)
        editor = editor.copy(selection = TextRange(start, end), composition = null)
    }

    fun goToLineNumber(line: Int) {
        selectedTab = 0
        val r = EditorLogic.lineRange(editor.text, line.coerceAtLeast(1))
        editor = editor.copy(selection = TextRange(r.min), composition = null)
    }

    // =========================================================================
    // Line editing commands
    // =========================================================================
    fun toggleComment() = applyEdit(EditorLogic.toggleComment(editor))
    fun duplicateLines() = applyEdit(EditorLogic.duplicateLines(editor))
    fun moveLines(up: Boolean) = applyEdit(EditorLogic.moveLines(editor, up))
    fun deleteLines() = applyEdit(EditorLogic.deleteLines(editor))
    fun indent(outdent: Boolean) {
        val multi = editor.text.substring(editor.selection.min, editor.selection.max).contains('\n')
        when {
            multi -> applyEdit(EditorLogic.indentLines(editor, outdent))
            outdent -> applyEdit(EditorLogic.dedent(editor))
            else -> applyEdit(EditorLogic.insert(editor, EditorLogic.INDENT))
        }
    }

    fun selectAll() {
        editor = editor.copy(selection = TextRange(0, editor.text.length))
    }

    // =========================================================================
    // Find / replace in the file
    // =========================================================================
    private fun findRegexOrNull(): Regex? {
        if (findQuery.isEmpty()) return null
        val body = if (findRegex) findQuery else Regex.escape(findQuery)
        val pattern = if (findWord) "\\b(?:$body)\\b" else body
        val opts = if (findCase) emptySet() else setOf(RegexOption.IGNORE_CASE)
        return runCatching { Regex(pattern, opts) }.getOrNull()
    }

    val findMatches: List<IntRange> by derivedStateOf {
        if (!findOpen) emptyList()
        else findRegexOrNull()?.findAll(editor.text)?.filter { !it.range.isEmpty() }
            ?.take(5000)?.map { it.range }?.toList() ?: emptyList()
    }

    /** Index of the selected match ("3 of 12"), or -1. */
    val findPosition: Int by derivedStateOf {
        val sel = editor.selection
        findMatches.indexOfFirst { it.first == sel.min && it.last + 1 == sel.max }
    }

    fun openFind(replace: Boolean) {
        findOpen = true
        replaceOpen = replace
        selectedTab = 0
        val sel = editor.selection
        if (!sel.collapsed) {
            val t = editor.text.substring(sel.min, sel.max)
            if (!t.contains('\n')) findQuery = t
        }
    }

    fun closeFind() {
        findOpen = false
        replaceOpen = false
    }

    fun findNext(forward: Boolean = true) {
        val m = findMatches
        if (m.isEmpty()) {
            if (findQuery.isNotEmpty()) {
                message = if (findRegexOrNull() == null) "Invalid regular expression" else "No results"
            }
            return
        }
        val sel = editor.selection
        val r = if (forward) m.firstOrNull { it.first >= sel.max } ?: m.first()
        else m.lastOrNull { it.last + 1 <= sel.min } ?: m.last()
        editor = editor.copy(selection = TextRange(r.first, r.last + 1), composition = null)
    }

    private fun replacementFor(match: String): String {
        val re = findRegexOrNull() ?: return replaceText
        return if (findRegex) runCatching { re.replace(match, replaceText) }.getOrDefault(replaceText) else replaceText
    }

    fun replaceCurrent() {
        val idx = findPosition
        if (idx < 0) {
            findNext(true)
            return
        }
        val r = findMatches[idx]
        val matched = editor.text.substring(r.first, r.last + 1)
        val rep = replacementFor(matched)
        val text = editor.text.substring(0, r.first) + rep + editor.text.substring(r.last + 1)
        applyEdit(TextFieldValue(text, TextRange(r.first + rep.length)))
        findNext(true)
    }

    fun replaceAll() {
        val re = findRegexOrNull() ?: return
        val count = findMatches.size
        if (count == 0) {
            message = "No results"
            return
        }
        val rep = replaceText
        val text = if (findRegex) re.replace(editor.text, rep) else re.replace(editor.text) { rep }
        applyEdit(TextFieldValue(text, TextRange(editor.selection.start.coerceAtMost(text.length))))
        message = "Replaced $count"
    }

    // =========================================================================
    // Search in all files (Ctrl+Shift+F)
    // =========================================================================
    fun searchInFiles(query: String, caseSensitive: Boolean) {
        if (query.isBlank()) return
        save(silent = true)
        viewModelScope.launch {
            val hits = withContext(Dispatchers.IO) {
                val out = ArrayList<CodeLocation>()
                for ((rel, size, _) in ws.listRecursive()) {
                    if (size > 1_000_000) continue
                    if (rel.substringAfterLast('.', "").lowercase(Locale.US) !in TEXT_EXT) continue
                    val f = ws.resolve(rel)
                    val lines = runCatching { f.readLines() }.getOrNull() ?: continue
                    lines.forEachIndexed { i, line ->
                        val col = line.indexOf(query, ignoreCase = !caseSensitive)
                        if (col >= 0 && out.size < 1000) {
                            out.add(CodeLocation(f.absolutePath, i + 1, col, line.substring(col, col + query.length), "", line.trim(), null))
                        }
                    }
                    if (out.size >= 1000) break
                }
                out
            }
            if (hits.isEmpty()) message = "No results for \"$query\""
            else locationResults = "${hits.size}${if (hits.size >= 1000) "+" else ""} result(s) for \"$query\"" to hits
        }
    }

    /** Workspace files for quick open (Ctrl+P). */
    fun allFiles(): List<String> = ws.listRecursive().map { it.first }.sorted()

    // =========================================================================
    // Run selection / tests
    // =========================================================================
    /** Shift+Enter: run the selection (or current line) in the Python console. */
    fun runSelection() {
        if (!needPython()) return
        val code = EditorLogic.selectionOrLine(editor)
        if (code.isBlank()) return
        selectedTab = 2
        terminal.runInConsole(code.trimIndent(), ws.resolve(currentFile).parentFile ?: ws.root)
    }

    fun runTests() {
        save(silent = true)
        selectedTab = 2
        terminal.runAtRoot("python -m pytest -q")
    }

    // =========================================================================
    // Breakpoints + debugger
    // =========================================================================
    private fun loadBreakpoints(): Map<String, Set<Int>> {
        val rows = (prefs.getString("breakpoints", "") ?: "").split('\n')
        val pairs = rows.mapNotNull { row ->
            val i = row.lastIndexOf('\t')
            val line = if (i > 0) row.substring(i + 1).toIntOrNull() else null
            if (line == null) null else row.substring(0, i) to line
        }
        return pairs.groupBy({ it.first }, { it.second }).mapValues { it.value.toSet() }
    }

    private fun saveBreakpoints() {
        val rows = breakpoints.flatMap { (p, ls) -> ls.map { "$p\t$it" } }
        prefs.edit().putString("breakpoints", rows.joinToString("\n")).apply()
    }

    val currentBreakpoints: Set<Int> get() = breakpoints[currentFile] ?: emptySet()

    /** Tap on a line number / F9. */
    fun toggleBreakpoint(line: Int) {
        if (!isPython) {
            message = "Breakpoints work in .py files"
            return
        }
        val cur = breakpoints[currentFile] ?: emptySet()
        val next = if (line in cur) cur - line else cur + line
        val without = breakpoints - currentFile
        breakpoints = if (next.isEmpty()) without else without + (currentFile to next)
        saveBreakpoints()
    }

    fun toggleBreakpointAtCursor() = toggleBreakpoint(EditorLogic.lineAndColumn(editor).first)

    fun clearBreakpoints() {
        breakpoints = emptyMap()
        saveBreakpoints()
        message = "All breakpoints removed"
    }

    /** The debug line marker for the file in the editor. */
    val debugLine: Int?
        get() = paused?.takeIf { it.rel == currentFile }?.line

    /** continue / over / into / out / stop */
    fun debugStep(cmd: String) {
        if (paused == null) return
        paused = null
        status = if (cmd == "stop") "Stopping…" else "Running…"
        debugCommands.put(cmd)
    }

    fun debugEval(expr: String) {
        if (expr.isBlank()) return
        if (paused == null) {
            message = "Evaluate works while paused at a breakpoint"
            return
        }
        debugLog.add("> $expr")
        debugCommands.put("eval:$expr")
    }

    private val debugCtl = object : DebugController {
        override fun paused(file: String, line: Int, varsJson: String, stackJson: String): String {
            val vars = runCatching {
                val a = JSONArray(varsJson)
                (0 until a.length()).map { i ->
                    val o = a.getJSONObject(i)
                    DebugVar(o.optString("name"), o.optString("type"), o.optString("value"), o.optString("scope"))
                }
            }.getOrDefault(emptyList())
            val stack = runCatching {
                val a = JSONArray(stackJson)
                (0 until a.length()).map { i ->
                    val o = a.getJSONObject(i)
                    StackFrame(o.optString("file"), o.optInt("line"), o.optString("func"))
                }
            }.getOrDefault(emptyList())
            val rel = ws.relative(File(file))
            viewModelScope.launch(Dispatchers.Main) { onPaused(DebugPause(file, rel, line, vars, stack)) }
            return debugCommands.take()
        }

        override fun evalResult(text: String) {
            viewModelScope.launch(Dispatchers.Main) { debugLog.add(text) }
        }
    }

    private fun onPaused(p: DebugPause) {
        val sameSpot = paused?.let { it.file == p.file && it.line == p.line } == true
        paused = p
        status = "⏸ Paused at ${Workspace.nameOf(p.rel ?: p.file)}:${p.line}"
        if (sameSpot) return // just refreshed after an evaluate
        if (p.rel != null) {
            if (p.rel != currentFile) openFile(p.rel)
            if (p.rel == currentFile) {
                val r = EditorLogic.lineRange(editor.text, p.line)
                editor = editor.copy(selection = TextRange(r.min), composition = null)
            }
        }
        if (selectedTab != 4) selectedTab = 0
    }

    fun openFrame(f: StackFrame) {
        val rel = ws.relative(File(f.file)) ?: return
        openFile(rel)
        goToLineNumber(f.line)
    }

    // =========================================================================
    // Hardware keyboard (Samsung DeX / Bluetooth keyboard): VS Code shortcuts
    // =========================================================================
    fun onShortcut(e: KeyEvent): Boolean {
        if (e.type != KeyEventType.KeyDown) return false
        val ctrl = e.isCtrlPressed
        val shift = e.isShiftPressed
        val alt = e.isAltPressed
        val k = e.key
        // Editing keys only belong to the editor (Tab in the terminal must stay Tab).
        val inEditor = selectedTab == 0 && currentFile.isNotEmpty()
        val editKey = (k == Key.Tab && !ctrl) || (shift && k == Key.Enter) ||
            (alt && (k == Key.DirectionUp || k == Key.DirectionDown)) ||
            (ctrl && (k == Key.Slash || k == Key.A || k == Key.Z || k == Key.Y || k == Key.K))
        if (editKey && !inEditor) return false
        when {
            ctrl && shift && k == Key.P -> palette = ">"
            ctrl && shift && k == Key.O -> palette = "@"
            ctrl && shift && k == Key.F -> palette = "%"
            ctrl && shift && k == Key.K -> deleteLines()
            ctrl && shift && k == Key.M -> selectedTab = 3
            ctrl && shift && k == Key.Z -> redo()
            ctrl && k == Key.S -> saveCommand()
            ctrl && k == Key.Z -> undo()
            ctrl && k == Key.Y -> redo()
            ctrl && k == Key.Slash -> toggleComment()
            ctrl && k == Key.F -> openFind(false)
            ctrl && k == Key.H -> openFind(true)
            ctrl && k == Key.P -> palette = ""
            ctrl && k == Key.G -> palette = ":"
            ctrl && k == Key.B -> explorerRequests++
            ctrl && k == Key.W -> if (currentFile.isNotEmpty()) closeTab(currentFile)
            ctrl && k == Key.Tab -> nextTab(if (shift) -1 else 1)
            ctrl && k == Key.Spacebar -> triggerSuggest()
            ctrl && k == Key.Grave -> selectedTab = 2
            ctrl && k == Key.A -> selectAll()
            ctrl && k == Key.F5 -> runOrStop()
            shift && alt && k == Key.F -> formatDocument()
            shift && alt && (k == Key.DirectionDown || k == Key.DirectionUp) -> duplicateLines()
            alt && k == Key.DirectionUp -> moveLines(true)
            alt && k == Key.DirectionDown -> moveLines(false)
            shift && k == Key.Enter -> runSelection()
            shift && k == Key.F12 -> findReferences()
            shift && k == Key.F5 -> if (running) stop()
            shift && k == Key.F11 -> debugStep("out")
            shift && k == Key.Tab -> indent(outdent = true)
            k == Key.Tab -> indent(outdent = false)
            k == Key.F1 -> palette = ">"
            k == Key.F2 -> askRename()
            k == Key.F5 -> debugOrContinue()
            k == Key.F9 -> toggleBreakpointAtCursor()
            k == Key.F10 -> debugStep("over")
            k == Key.F11 -> debugStep("into")
            k == Key.F12 -> goToDefinition()
            k == Key.Escape && findOpen -> closeFind()
            else -> return false
        }
        return true
    }

    override fun onCleared() {
        // Never leave the script thread waiting for a debugger command.
        if (paused != null) debugCommands.put("stop")
        super.onCleared()
    }

    fun nextTab(delta: Int) {
        if (openTabs.isEmpty()) return
        val i = openTabs.indexOf(currentFile)
        val n = ((i + delta) % openTabs.size + openTabs.size) % openTabs.size
        openFile(openTabs[n])
    }

    private companion object {
        val ERROR_STYLE = SpanStyle(background = IdeColors.error.copy(alpha = 0.22f), textDecoration = TextDecoration.Underline)
        val WARNING_STYLE = SpanStyle(background = IdeColors.className.copy(alpha = 0.16f), textDecoration = TextDecoration.Underline)
        val FIND_STYLE = SpanStyle(background = IdeColors.accent.copy(alpha = 0.28f))
        val FIND_CURRENT_STYLE = SpanStyle(background = IdeColors.number.copy(alpha = 0.55f))
        val TEXT_EXT = setOf(
            "py", "txt", "md", "csv", "json", "yaml", "yml", "toml", "cfg", "ini", "html",
            "css", "js", "sh", "xml", "tsv", "sql", "",
        )
    }
}
