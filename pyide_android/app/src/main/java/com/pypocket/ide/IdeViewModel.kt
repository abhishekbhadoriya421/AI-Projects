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

class IdeViewModel(app: Application) : AndroidViewModel(app) {

    private val engine = PythonEngine(app)
    private val repo = ScriptRepository(app)
    private val prefs = app.getSharedPreferences("pypocket", Context.MODE_PRIVATE)
    private val console = ConsoleBuffer()

    // ---- Editor state -------------------------------------------------------
    var editor by mutableStateOf(TextFieldValue(""))
        private set
    var currentFile by mutableStateOf("untitled.py")
        private set
    var dirty by mutableStateOf(false)
        private set
    var fontSize by mutableFloatStateOf(prefs.getFloat("font_size", 14f))
        private set
    var completion by mutableStateOf(Completion.EMPTY)
        private set
    var suggestionsEnabled by mutableStateOf(prefs.getBoolean("suggestions", true))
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
    var stdinText by mutableStateOf("")

    // ---- Misc UI ------------------------------------------------------------
    val files = mutableStateListOf<String>()
    var selectedTab by mutableIntStateOf(0)
    var message by mutableStateOf<String?>(null)

    // ---- Undo / redo --------------------------------------------------------
    private val undoStack = ArrayDeque<TextFieldValue>()
    private val redoStack = ArrayDeque<TextFieldValue>()
    private var lastSnapshotAt = 0L
    var canUndo by mutableStateOf(false)
        private set
    var canRedo by mutableStateOf(false)
        private set

    private var completionJob: Job? = null

    init {
        repo.installStarters()
        refreshFiles()
        val last = prefs.getString("last_file", null)
        val first = when {
            last != null && repo.exists(last) -> last
            files.isNotEmpty() -> files.first()
            else -> null
        }
        if (first != null) loadFile(first) else newFile("main.py")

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
    }

    // =========================================================================
    // Editing
    // =========================================================================
    fun onEditorChange(incoming: TextFieldValue) {
        val processed = EditorLogic.process(editor, incoming)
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
            // Cursor tapped elsewhere: old suggestions no longer apply.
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
        if (!suggestionsEnabled || !pythonReady || !worthAsking) {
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

    private fun recordUndo(previous: TextFieldValue) {
        val now = System.currentTimeMillis()
        // Group keystrokes typed in quick succession into one undo step.
        if (undoStack.isEmpty() || now - lastSnapshotAt > 700) {
            undoStack.addLast(previous)
            if (undoStack.size > 300) undoStack.removeFirst()
        }
        lastSnapshotAt = now
        redoStack.clear()
        updateUndoFlags()
    }

    fun undo() {
        val prev = undoStack.removeLastOrNull() ?: return
        redoStack.addLast(editor)
        editor = prev
        dirty = true
        lastSnapshotAt = 0
        completion = Completion.EMPTY
        updateUndoFlags()
    }

    fun redo() {
        val next = redoStack.removeLastOrNull() ?: return
        undoStack.addLast(editor)
        editor = next
        dirty = true
        lastSnapshotAt = 0
        completion = Completion.EMPTY
        updateUndoFlags()
    }

    private fun clearHistory() {
        undoStack.clear()
        redoStack.clear()
        updateUndoFlags()
    }

    private fun updateUndoFlags() {
        canUndo = undoStack.isNotEmpty()
        canRedo = redoStack.isNotEmpty()
    }

    fun changeFontSize(delta: Float) {
        fontSize = (fontSize + delta).coerceIn(9f, 26f)
        prefs.edit().putFloat("font_size", fontSize).apply()
    }

    fun goToLine(line: Int) {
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
        save(silent = true)
        console.clear()
        consoleText = AnnotatedString("")
        plots.clear()
        errorLine = null
        completion = Completion.EMPTY
        running = true
        selectedTab = 1
        status = "Running $currentFile…"
        val code = editor.text
        val workDir = repo.dir.absolutePath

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
            val result = engine.run(code, stdinText, workDir, console)
            ticker.cancel()
            result.crash?.let { console.write("\n[PyPocket internal error] $it\n", true) }
            val bitmaps = withContext(Dispatchers.Default) {
                result.images.mapNotNull { bytes ->
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
                }
            }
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
    // Files
    // =========================================================================
    fun refreshFiles() {
        files.clear()
        files.addAll(repo.list())
    }

    private fun loadFile(name: String) {
        editor = TextFieldValue(repo.read(name))
        currentFile = name
        dirty = false
        errorLine = null
        completion = Completion.EMPTY
        clearHistory()
        prefs.edit().putString("last_file", name).apply()
    }

    fun openFile(name: String) {
        if (name == currentFile) return
        save(silent = true)
        runCatching { loadFile(name) }.onFailure { message = "Could not open $name" }
        selectedTab = 0
    }

    fun save(silent: Boolean = false) {
        // Every file is written to disk when created, so "not dirty" means saved.
        if (!dirty) {
            if (!silent) message = "Already saved"
            return
        }
        runCatching { repo.write(currentFile, editor.text) }
            .onSuccess {
                dirty = false
                refreshFiles()
                if (!silent) message = "Saved $currentFile"
            }
            .onFailure { message = "Save failed: ${it.message}" }
    }

    fun newFile(rawName: String) {
        save(silent = true)
        val name = repo.uniqueName(ScriptRepository.sanitize(rawName))
        repo.write(name, "# $name\n\n")
        refreshFiles()
        loadFile(name)
        editor = editor.copy(selection = TextRange(editor.text.length))
        selectedTab = 0
    }

    fun renameFile(from: String, rawTo: String) {
        val to = ScriptRepository.sanitize(rawTo)
        if (from == to) return
        if (from == currentFile) save(silent = true)
        if (repo.rename(from, to)) {
            if (from == currentFile) {
                currentFile = to
                prefs.edit().putString("last_file", to).apply()
            }
            refreshFiles()
            message = "Renamed to $to"
        } else {
            message = "A file named $to already exists"
        }
    }

    fun deleteFile(name: String) {
        repo.delete(name)
        refreshFiles()
        if (name == currentFile) {
            dirty = false
            if (files.isNotEmpty()) loadFile(files.first()) else newFile("main.py")
        }
        message = "Deleted $name"
    }

    fun importFile(uri: Uri) {
        runCatching { repo.importFrom(uri) }
            .onSuccess { (name, text) ->
                save(silent = true)
                repo.write(name, text)
                refreshFiles()
                loadFile(name)
                selectedTab = 0
                message = "Imported $name"
            }
            .onFailure { message = "Import failed: ${it.message}" }
    }

    fun restoreLessons() {
        repo.installStarters(force = true)
        refreshFiles()
        message = "Starter lessons restored"
    }
}
