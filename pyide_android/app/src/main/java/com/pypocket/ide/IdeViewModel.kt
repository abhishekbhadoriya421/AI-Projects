package com.pypocket.ide

import android.app.Application
import android.content.Context
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.AnnotatedString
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
        val processed = if (isPython) EditorLogic.process(editor, incoming) else incoming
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
        when {
            textChanged -> scheduleCompletion()
            cursorMoved -> {
                completionJob?.cancel()
                completion = Completion.EMPTY
            }
        }
    }

    fun insertSymbol(symbol: String) {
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
        val addParen = s.type == "function" || s.type == "class"
        applyEdit(EditorLogic.applySuggestion(editor, s.insert, addParen))
    }

    fun toggleSuggestions() {
        suggestionsEnabled = !suggestionsEnabled
        prefs.edit().putBoolean("suggestions", suggestionsEnabled).apply()
        if (!suggestionsEnabled) completion = Completion.EMPTY
        message = if (suggestionsEnabled) "Code suggestions on" else "Code suggestions off"
    }

    private fun scheduleCompletion() {
        completionJob?.cancel()
        val snapshot = editor
        val sel = snapshot.selection
        val prev = if (sel.collapsed && sel.start > 0) snapshot.text[sel.start - 1] else null
        val worthAsking = prev != null &&
            (prev.isLetterOrDigit() || prev == '_' || prev == '.' || prev == '(' || prev == ',')
        if (!suggestionsEnabled || !pythonReady || !worthAsking || !isPython) {
            completion = Completion.EMPTY
            return
        }
        completionJob = viewModelScope.launch {
            delay(180) // debounce: only ask once the user pauses typing
            val (line, col) = EditorLogic.lineAndColumn(snapshot)
            val result = engine.complete(snapshot.text, line, col)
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

    private fun run() {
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
        selectedTab = 1
        val name = Workspace.nameOf(currentFile)
        status = "Running $name…"
        val file = ws.resolve(currentFile)
        errorFile = currentFile
        val req = RunRequest(
            code = editor.text,
            filePath = file.absolutePath,
            workDir = (file.parentFile ?: ws.root).absolutePath,
            root = ws.root.absolutePath,
            stdinText = stdinText,
        )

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
}
