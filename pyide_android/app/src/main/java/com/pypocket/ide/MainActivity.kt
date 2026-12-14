package com.pypocket.ide

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Redo
import androidx.compose.material.icons.automirrored.filled.Undo
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Save
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Tab
import androidx.compose.material3.ScrollableTabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.compose.ui.input.key.onPreviewKeyEvent
import com.pypocket.ide.ui.CodeEditor
import com.pypocket.ide.ui.CommandPalette
import com.pypocket.ide.ui.DebugPanel
import com.pypocket.ide.ui.DebugToolbar
import com.pypocket.ide.ui.DocDialog
import com.pypocket.ide.ui.FindBar
import com.pypocket.ide.ui.LocationsDialog
import com.pypocket.ide.ui.PaletteCommand
import com.pypocket.ide.ui.ProblemsPanel
import com.pypocket.ide.ui.SettingsDialog
import com.pypocket.ide.ui.StatusBar
import com.pypocket.ide.ui.EditorLogic
import java.io.File
import com.pypocket.ide.ui.ConfirmDeleteDialog
import com.pypocket.ide.ui.ConnectDialog
import com.pypocket.ide.ui.EditorTabs
import com.pypocket.ide.ui.ExplorerActions
import com.pypocket.ide.ui.ExplorerPanel
import com.pypocket.ide.ui.IdeColors
import com.pypocket.ide.ui.NameDialog
import com.pypocket.ide.ui.OutputPanel
import com.pypocket.ide.ui.PyPocketTheme
import com.pypocket.ide.ui.SuggestionBar
import com.pypocket.ide.ui.SymbolBar
import com.pypocket.ide.ui.TerminalPanel
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {

    private val vm: IdeViewModel by viewModels()

    /** Set while we're away in Settings granting "All files access". */
    private var wantShared = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            PyPocketTheme {
                IdeScreen(
                    vm,
                    onShare = ::shareScript,
                    onShared = ::requestShared,
                    onServer = ::toggleServer,
                )
            }
        }
    }

    override fun onResume() {
        super.onResume()
        if (wantShared) {
            wantShared = false
            if (vm.ws.canUseShared()) vm.setSharedWorkspace(true)
            else vm.message = "\"All files access\" wasn't allowed, so files stay in app storage"
        }
    }

    override fun onPause() {
        super.onPause()
        vm.save(silent = true) // never lose work when switching apps
    }

    private fun shareScript() {
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_SUBJECT, Workspace.nameOf(vm.currentFile))
            putExtra(Intent.EXTRA_TEXT, vm.editor.text)
        }
        startActivity(Intent.createChooser(send, "Share ${Workspace.nameOf(vm.currentFile)}"))
    }

    private fun requestShared(on: Boolean) {
        if (!on) {
            vm.setSharedWorkspace(false); return
        }
        if (vm.ws.canUseShared()) {
            vm.setSharedWorkspace(true); return
        }
        // Android 11+: "All files access" is granted on a system settings page.
        wantShared = true
        val intent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:$packageName"))
        } else {
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))
        }
        runCatching { startActivity(intent) }.onFailure {
            runCatching { startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION)) }
        }
        vm.message = "Turn on \"Allow access to manage all files\" for PyPocket, then come back"
    }

    private fun toggleServer(on: Boolean) {
        if (on && Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            // The notification keeps the connection alive; ask once, works either way.
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
        vm.setServer(on)
    }
}

/** What the name dialog is for. */
private sealed class NameRequest {
    data class NewFile(val dir: String) : NameRequest()
    data class NewFolder(val dir: String) : NameRequest()
    data class Rename(val path: String) : NameRequest()
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun IdeScreen(
    vm: IdeViewModel,
    onShare: () -> Unit,
    onShared: (Boolean) -> Unit,
    onServer: (Boolean) -> Unit,
) {
    val snackbar = remember { SnackbarHostState() }
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    var nameRequest by remember { mutableStateOf<NameRequest?>(null) }
    var deleteTarget by remember { mutableStateOf<String?>(null) }
    var menuOpen by remember { mutableStateOf(false) }
    var showConnect by remember { mutableStateOf(false) }
    var showSettings by remember { mutableStateOf(false) }
    var importDir by remember { mutableStateOf("") }
    var token by remember { mutableStateOf(vm.serverToken) }
    val server by ServerService.state.collectAsState()

    val importer = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) vm.importFile(uri, importDir)
    }

    LaunchedEffect(vm.message) {
        vm.message?.let {
            snackbar.showSnackbar(it)
            vm.message = null
        }
    }
    LaunchedEffect(server.error) { server.error?.let { vm.message = it } }

    BackHandler(enabled = drawer.isOpen) { scope.launch { drawer.close() } }
    BackHandler(enabled = !drawer.isOpen && vm.findOpen) { vm.closeFind() }
    LaunchedEffect(vm.explorerRequests) {
        if (vm.explorerRequests > 0) {
            vm.refreshTree()
            drawer.open()
        }
    }

    fun closeDrawer() = scope.launch { drawer.close() }

    val actions = ExplorerActions(
        onToggle = vm::toggleFolder,
        onOpen = { vm.openFile(it); closeDrawer() },
        onRun = { vm.openFile(it); closeDrawer(); vm.runOrStop() },
        onNewFile = { nameRequest = NameRequest.NewFile(it) },
        onNewFolder = { nameRequest = NameRequest.NewFolder(it) },
        onRename = { nameRequest = NameRequest.Rename(it) },
        onDelete = { deleteTarget = it },
        onTerminalHere = { dir ->
            closeDrawer()
            vm.selectedTab = 2
            vm.terminal.submit("cd '${dir.replace("'", "'\\''")}'")
        },
        onRefresh = vm::refreshTree,
        onCollapse = vm::collapseAll,
        onImport = { dir ->
            importDir = dir
            importer.launch(arrayOf("text/*", "application/octet-stream", "application/x-python", "application/json"))
        },
    )

    ModalNavigationDrawer(
        drawerState = drawer,
        gesturesEnabled = drawer.isOpen, // don't steal sideways swipes from the editor
        drawerContent = {
            ModalDrawerSheet(drawerContainerColor = IdeColors.surface) {
                ExplorerPanel(
                    nodes = vm.tree,
                    expanded = vm.expanded,
                    current = vm.currentFile,
                    workspaceLabel = vm.workspaceLabel,
                    actions = actions,
                )
            }
        },
    ) {
        Scaffold(
            containerColor = IdeColors.background,
            snackbarHost = { SnackbarHost(snackbar) },
            topBar = {
                TopAppBar(
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = IdeColors.surface),
                    navigationIcon = {
                        IconButton(onClick = { vm.refreshTree(); scope.launch { drawer.open() } }) {
                            Icon(Icons.Filled.Menu, "Explorer", tint = IdeColors.accent)
                        }
                    },
                    title = {
                        Column {
                            Text(
                                (if (vm.currentFile.isEmpty()) "No file open" else Workspace.nameOf(vm.currentFile)) +
                                    if (vm.dirty) " •" else "",
                                fontFamily = FontFamily.Monospace,
                                fontSize = 16.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                if (server.running) "⇄ Termux · " + vm.status else vm.status,
                                fontSize = 11.sp,
                                color = IdeColors.dim,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    },
                    actions = {
                        IconButton(onClick = { vm.palette = "" }) {
                            Icon(Icons.Filled.Search, "Command palette / quick open")
                        }
                        if (vm.selectedTab == 0) {
                            IconButton(onClick = vm::undo, enabled = vm.canUndo) {
                                Icon(Icons.AutoMirrored.Filled.Undo, "Undo")
                            }
                            IconButton(onClick = vm::redo, enabled = vm.canRedo) {
                                Icon(Icons.AutoMirrored.Filled.Redo, "Redo")
                            }
                        }
                        RunButton(running = vm.running, ready = vm.pythonReady, onClick = vm::runOrStop)
                        Box {
                            IconButton(onClick = { menuOpen = true }) {
                                Icon(Icons.Filled.MoreVert, "More")
                            }
                            DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                                DropdownMenuItem(
                                    text = { Text("Save") },
                                    leadingIcon = { Icon(Icons.Filled.Save, null) },
                                    onClick = { menuOpen = false; vm.saveCommand() },
                                )
                                DropdownMenuItem(text = { Text("New file…") }, onClick = {
                                    menuOpen = false
                                    nameRequest = NameRequest.NewFile(Workspace.parentOf(vm.currentFile))
                                })
                                DropdownMenuItem(text = { Text("New folder…") }, onClick = {
                                    menuOpen = false
                                    nameRequest = NameRequest.NewFolder(Workspace.parentOf(vm.currentFile))
                                })
                                DropdownMenuItem(text = { Text("Import file…") }, onClick = {
                                    menuOpen = false
                                    importDir = Workspace.parentOf(vm.currentFile)
                                    importer.launch(arrayOf("text/*", "application/octet-stream", "application/x-python", "application/json"))
                                })
                                DropdownMenuItem(text = { Text("Share / export file") }, onClick = { menuOpen = false; onShare() })
                                HorizontalDivider()
                                DropdownMenuItem(text = { Text("Command palette…") }, onClick = { menuOpen = false; vm.palette = ">" })
                                DropdownMenuItem(text = { Text("Find / replace") }, onClick = { menuOpen = false; vm.openFind(true) })
                                DropdownMenuItem(text = { Text("Search in all files…") }, onClick = { menuOpen = false; vm.palette = "%" })
                                DropdownMenuItem(text = { Text("Format document") }, onClick = { menuOpen = false; vm.formatDocument() })
                                DropdownMenuItem(text = { Text("▶ Start debugging") }, onClick = { menuOpen = false; vm.debugOrContinue() })
                                DropdownMenuItem(text = { Text("Run tests (pytest)") }, onClick = { menuOpen = false; vm.runTests() })
                                HorizontalDivider()
                                DropdownMenuItem(text = { Text("Connect Termux…") }, onClick = { menuOpen = false; showConnect = true })
                                DropdownMenuItem(text = { Text("Settings…") }, onClick = { menuOpen = false; showSettings = true })
                                HorizontalDivider()
                                DropdownMenuItem(text = { Text("Clear output") }, onClick = { menuOpen = false; vm.clearOutput() })
                                DropdownMenuItem(text = { Text("Restore starter lessons") }, onClick = { menuOpen = false; vm.restoreLessons() })
                            }
                        }
                    },
                )
            },
        ) { inner ->
            Column(
                Modifier
                    .fillMaxSize()
                    .padding(inner)
                    .consumeWindowInsets(inner)
                    .imePadding() // keeps the symbol bar glued to the top of the keyboard
                    .onPreviewKeyEvent { vm.onShortcut(it) }, // hardware keyboard: VS Code shortcuts
            ) {
                ScrollableTabRow(
                    selectedTabIndex = vm.selectedTab,
                    containerColor = IdeColors.surface,
                    contentColor = IdeColors.accent,
                    edgePadding = 0.dp,
                ) {
                    Tab(selected = vm.selectedTab == 0, onClick = { vm.selectedTab = 0 }, text = { Text("Editor") })
                    Tab(selected = vm.selectedTab == 1, onClick = { vm.selectedTab = 1 }, text = {
                        val count = vm.plots.size
                        if (count > 0) {
                            BadgedBox(badge = { Badge { Text("$count") } }) { Text("Output") }
                        } else {
                            Text(if (vm.errorLine != null) "Output ⚠" else "Output")
                        }
                    })
                    Tab(selected = vm.selectedTab == 2, onClick = { vm.selectedTab = 2 }, text = {
                        Text(if (vm.terminal.busy) "Terminal ●" else "Terminal")
                    })
                    Tab(selected = vm.selectedTab == 3, onClick = { vm.selectedTab = 3 }, text = {
                        val (e, w) = vm.problemCounts()
                        Text(if (e + w > 0) "Problems ${e + w}" else "Problems", color = if (e > 0) IdeColors.error else Color.Unspecified)
                    })
                    Tab(selected = vm.selectedTab == 4, onClick = { vm.selectedTab = 4 }, text = {
                        Text(if (vm.paused != null) "Debug ⏸" else if (vm.debugging) "Debug ●" else "Debug")
                    })
                }
                when (vm.selectedTab) {
                    0 -> {
                        EditorTabs(
                            tabs = vm.openTabs,
                            current = vm.currentFile,
                            dirty = vm.dirty,
                            onSelect = vm::openFile,
                            onClose = { vm.closeTab(it) },
                        )
                        if (vm.debugging) {
                            val p = vm.paused
                            DebugToolbar(
                                pausedAt = p?.let { "${Workspace.nameOf(it.rel ?: it.file)}:${it.line}" },
                                onContinue = { vm.debugStep("continue") },
                                onOver = { vm.debugStep("over") },
                                onInto = { vm.debugStep("into") },
                                onOut = { vm.debugStep("out") },
                                onStop = { vm.runOrStop() },
                            )
                        }
                        if (vm.findOpen) {
                            FindBar(
                                query = vm.findQuery, onQuery = { vm.findQuery = it },
                                replace = vm.replaceText, onReplace = { vm.replaceText = it },
                                showReplace = vm.replaceOpen, onToggleReplace = { vm.replaceOpen = !vm.replaceOpen },
                                matchCase = vm.findCase, onMatchCase = { vm.findCase = !vm.findCase },
                                regex = vm.findRegex, onRegex = { vm.findRegex = !vm.findRegex },
                                word = vm.findWord, onWord = { vm.findWord = !vm.findWord },
                                position = vm.findPosition, count = vm.findMatches.size,
                                onNext = { vm.findNext(true) }, onPrev = { vm.findNext(false) },
                                onReplaceOne = vm::replaceCurrent, onReplaceAll = vm::replaceAll,
                                onClose = vm::closeFind,
                            )
                        }
                        Box(Modifier.weight(1f)) {
                            if (vm.currentFile.isEmpty()) {
                                Text(
                                    "No file open.\nTap ☰ to open the Explorer, or ⋮ → New file.",
                                    color = IdeColors.dim,
                                    modifier = Modifier.padding(24.dp),
                                )
                            } else {
                                CodeEditor(
                                    value = vm.editor,
                                    onValueChange = vm::onEditorChange,
                                    fontSize = vm.fontSize,
                                    errorLine = vm.errorLine,
                                    highlight = vm.isPython,
                                    marks = vm.editorMarks,
                                    breakpoints = vm.currentBreakpoints,
                                    debugLine = vm.debugLine,
                                    problemLines = vm.problemLines,
                                    onGutterTap = vm::toggleBreakpoint,
                                )
                            }
                        }
                        if (vm.currentFile.isNotEmpty()) {
                            val (line, col) = EditorLogic.lineAndColumn(vm.editor)
                            val (errs, warns) = vm.problemCounts()
                            StatusBar(
                                line = line, col = col + 1, errors = errs, warnings = warns,
                                language = if (vm.isPython) "Python 3.10" else vm.currentFile.substringAfterLast('.', "Plain text").uppercase(),
                                extra = when {
                                    vm.paused != null -> "⏸ Debug"
                                    vm.debugging -> "● Debug"
                                    server.running -> "⇄ Termux"
                                    else -> null
                                },
                                onProblems = { vm.selectedTab = 3 },
                                onGoToLine = { vm.palette = ":" },
                            )
                            SuggestionBar(
                                completion = vm.completion,
                                onPick = vm::pickSuggestion,
                                onLongPress = vm::suggestionDocs,
                            )
                            SymbolBar(onKey = vm::insertSymbol)
                        }
                    }
                    1 -> Box(Modifier.weight(1f)) {
                        OutputPanel(
                            consoleText = vm.consoleText,
                            plots = vm.plots,
                            running = vm.running,
                            errorLine = vm.errorLine,
                            stdinText = vm.stdinText,
                            onStdinChange = { vm.stdinText = it },
                            onGoToLine = vm::goToLine,
                        )
                    }
                    3 -> Box(Modifier.weight(1f)) {
                        ProblemsPanel(
                            problems = if (vm.problemsFile == vm.currentFile) vm.problems else emptyList(),
                            fileName = Workspace.nameOf(vm.currentFile).ifEmpty { "No file" },
                            lintEnabled = vm.lintEnabled,
                            onOpen = vm::goToProblem,
                            onEnableLint = vm::toggleLint,
                        )
                    }
                    4 -> Box(Modifier.weight(1f)) {
                        DebugPanel(
                            debugging = vm.debugging,
                            pause = vm.paused,
                            breakpoints = vm.breakpoints,
                            log = vm.debugLog,
                            canDebug = vm.isPython && vm.pythonReady && !vm.running,
                            onStart = vm::debugOrContinue,
                            onStep = { if (it == "stop") vm.runOrStop() else vm.debugStep(it) },
                            onEval = vm::debugEval,
                            onFrame = vm::openFrame,
                            onBreakpoint = { file, line -> vm.openFile(file); vm.goToLineNumber(line) },
                            onClearBreakpoints = vm::clearBreakpoints,
                        )
                    }
                    else -> Box(Modifier.weight(1f)) {
                        val t = vm.terminal
                        TerminalPanel(
                            text = t.text,
                            prompt = t.prompt,
                            busy = t.busy,
                            fontSize = vm.fontSize,
                            onSubmit = t::submit,
                            onInterrupt = t::interrupt,
                            onClear = t::clear,
                            historyPrev = t::historyPrev,
                            historyNext = t::historyNext,
                        )
                    }
                }
            }
        }
    }

    nameRequest?.let { req ->
        when (req) {
            is NameRequest.NewFile -> NameDialog(
                title = if (req.dir.isEmpty()) "New file" else "New file in ${req.dir}/",
                initial = "my_script.py",
                confirmLabel = "Create",
                hint = "Any type: .py, .txt, .csv, .json, .md… Use a/b.py to create folders too.",
                onConfirm = { vm.newFile(req.dir, it); nameRequest = null; closeDrawer() },
                onDismiss = { nameRequest = null },
            )
            is NameRequest.NewFolder -> NameDialog(
                title = if (req.dir.isEmpty()) "New folder" else "New folder in ${req.dir}/",
                initial = "my_project",
                confirmLabel = "Create",
                onConfirm = { vm.newFolder(req.dir, it); nameRequest = null },
                onDismiss = { nameRequest = null },
            )
            is NameRequest.Rename -> NameDialog(
                title = "Rename ${Workspace.nameOf(req.path)}",
                initial = Workspace.nameOf(req.path),
                confirmLabel = "Rename",
                onConfirm = { vm.rename(req.path, it); nameRequest = null },
                onDismiss = { nameRequest = null },
            )
        }
    }
    deleteTarget?.let { target ->
        ConfirmDeleteDialog(
            name = Workspace.nameOf(target),
            isFolder = vm.ws.isDir(target),
            onConfirm = { vm.delete(target); deleteTarget = null },
            onDismiss = { deleteTarget = null },
        )
    }
    vm.palette?.let { initial ->
        CommandPalette(
            initial = initial,
            files = remember(initial) { vm.allFiles() },
            commands = paletteCommands(vm, onNewFile = { nameRequest = NameRequest.NewFile(Workspace.parentOf(vm.currentFile)) },
                onNewFolder = { nameRequest = NameRequest.NewFolder(Workspace.parentOf(vm.currentFile)) },
                onSettings = { showSettings = true }, onConnect = { showConnect = true }, onShare = onShare),
            loadSymbols = { vm.symbols() },
            onOpenFile = vm::openFile,
            onSymbol = vm::goToSymbol,
            onLine = vm::goToLineNumber,
            onSearch = { vm.searchInFiles(it, caseSensitive = false) },
            onDismiss = { vm.palette = null },
        )
    }
    vm.docPopup?.let { (title, text) ->
        DocDialog(title, text) { vm.docPopup = null }
    }
    vm.locationResults?.let { (title, items) ->
        LocationsDialog(
            title = title,
            items = items,
            relative = { p -> vm.ws.relative(File(p)) ?: p },
            onOpen = vm::openAt,
            onDismiss = { vm.locationResults = null },
        )
    }
    vm.renameRequest?.let { old ->
        NameDialog(
            title = "Rename symbol $old",
            initial = old,
            confirmLabel = "Rename",
            hint = "Renames it everywhere it's used, in all files of the project (F2)",
            onConfirm = { vm.renameSymbol(it) },
            onDismiss = { vm.renameRequest = null },
        )
    }
    if (showSettings) {
        SettingsDialog(
            suggestions = vm.suggestionsEnabled, onSuggestions = vm::toggleSuggestions,
            autoClose = vm.autoClose, onAutoClose = vm::toggleAutoClose,
            lint = vm.lintEnabled, onLint = vm::toggleLint,
            formatOnSave = vm.formatOnSave, onFormatOnSave = vm::toggleFormatOnSave,
            fontSize = vm.fontSize, onFont = vm::changeFontSize,
            onDismiss = { showSettings = false },
        )
    }
    if (showConnect) {
        ConnectDialog(
            serverOn = server.running,
            serverError = server.error,
            token = token,
            port = RemoteServer.DEFAULT_PORT,
            sharedOn = vm.ws.usesShared,
            workspacePath = vm.ws.root.absolutePath,
            onServer = onServer,
            onShared = onShared,
            onNewToken = { token = vm.newServerToken(); vm.message = "New token: run pypocket login again in Termux" },
            onCopied = { vm.message = it },
            onDismiss = { showConnect = false },
        )
    }
}

@Composable
private fun RunButton(running: Boolean, ready: Boolean, onClick: () -> Unit) {
    Button(
        onClick = onClick,
        enabled = ready || running,
        colors = ButtonDefaults.buttonColors(
            containerColor = if (running) IdeColors.stop else IdeColors.run,
            contentColor = Color(0xFF11111B),
        ),
        contentPadding = ButtonDefaults.ButtonWithIconContentPadding,
        modifier = Modifier.padding(horizontal = 4.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            when {
                !ready -> CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp, color = Color(0xFF11111B))
                running -> Icon(Icons.Filled.Stop, null, Modifier.size(18.dp))
                else -> Icon(Icons.Filled.PlayArrow, null, Modifier.size(18.dp))
            }
            Spacer(Modifier.width(4.dp))
            Text(if (running) "Stop" else "Run", fontWeight = FontWeight.Bold)
        }
    }
}

/** Everything the command palette (">") can do, with VS Code's shortcuts. */
private fun paletteCommands(
    vm: IdeViewModel,
    onNewFile: () -> Unit,
    onNewFolder: () -> Unit,
    onSettings: () -> Unit,
    onConnect: () -> Unit,
    onShare: () -> Unit,
): List<PaletteCommand> = listOf(
    PaletteCommand("Go to Definition", "F12", vm::goToDefinition),
    PaletteCommand("Show Documentation (hover)", "ⓘ", vm::showDocs),
    PaletteCommand("Find All References", "Shift+F12", vm::findReferences),
    PaletteCommand("Rename Symbol", "F2", vm::askRename),
    PaletteCommand("Format Document (autopep8)", "Shift+Alt+F") { vm.formatDocument() },
    PaletteCommand("Trigger Suggest", "Ctrl+Space", vm::triggerSuggest),
    PaletteCommand("Go to Symbol in File…", "Ctrl+Shift+O") { vm.palette = "@" },
    PaletteCommand("Go to Line…", "Ctrl+G") { vm.palette = ":" },
    PaletteCommand("Go to File…", "Ctrl+P") { vm.palette = "" },
    PaletteCommand("Find", "Ctrl+F") { vm.openFind(false) },
    PaletteCommand("Replace", "Ctrl+H") { vm.openFind(true) },
    PaletteCommand("Search in All Files…", "Ctrl+Shift+F") { vm.palette = "%" },
    PaletteCommand("Toggle Line Comment", "Ctrl+/", vm::toggleComment),
    PaletteCommand("Duplicate Line", "Shift+Alt+↓", vm::duplicateLines),
    PaletteCommand("Move Line Up", "Alt+↑") { vm.moveLines(true) },
    PaletteCommand("Move Line Down", "Alt+↓") { vm.moveLines(false) },
    PaletteCommand("Delete Line", "Ctrl+Shift+K", vm::deleteLines),
    PaletteCommand("Indent Lines", "Tab") { vm.indent(false) },
    PaletteCommand("Outdent Lines", "Shift+Tab") { vm.indent(true) },
    PaletteCommand("Select All", "Ctrl+A", vm::selectAll),
    PaletteCommand("Run Python File", "Ctrl+F5") { if (!vm.running) vm.runOrStop() },
    PaletteCommand("Start Debugging / Continue", "F5", vm::debugOrContinue),
    PaletteCommand("Step Over", "F10") { vm.debugStep("over") },
    PaletteCommand("Step Into", "F11") { vm.debugStep("into") },
    PaletteCommand("Step Out", "Shift+F11") { vm.debugStep("out") },
    PaletteCommand("Stop", "Shift+F5") { if (vm.running) vm.runOrStop() },
    PaletteCommand("Toggle Breakpoint", "F9", vm::toggleBreakpointAtCursor),
    PaletteCommand("Remove All Breakpoints", "", vm::clearBreakpoints),
    PaletteCommand("Run Selection/Line in Python Console", "Shift+Enter", vm::runSelection),
    PaletteCommand("Run Tests (pytest)", "", vm::runTests),
    PaletteCommand("Open Python Console (REPL)", "") {
        vm.selectedTab = 2
        if (!vm.terminal.replMode) vm.terminal.runAtRoot("python")
    },
    PaletteCommand("Show Problems", "Ctrl+Shift+M") { vm.selectedTab = 3 },
    PaletteCommand("Show Terminal", "Ctrl+`") { vm.selectedTab = 2 },
    PaletteCommand("Show Output", "") { vm.selectedTab = 1 },
    PaletteCommand("Show Run and Debug", "") { vm.selectedTab = 4 },
    PaletteCommand("Show Explorer", "Ctrl+B") { vm.explorerRequests++ },
    PaletteCommand("New File…", "", onNewFile),
    PaletteCommand("New Folder…", "", onNewFolder),
    PaletteCommand("Save", "Ctrl+S", vm::saveCommand),
    PaletteCommand("Close Editor", "Ctrl+W") { if (vm.currentFile.isNotEmpty()) vm.closeTab(vm.currentFile) },
    PaletteCommand("Next Editor", "Ctrl+Tab") { vm.nextTab(1) },
    PaletteCommand("Share / Export File", "", onShare),
    PaletteCommand("Toggle Code Suggestions", "", vm::toggleSuggestions),
    PaletteCommand("Toggle Auto-close Brackets", "", vm::toggleAutoClose),
    PaletteCommand("Toggle Live Problems", "", vm::toggleLint),
    PaletteCommand("Toggle Format on Save", "", vm::toggleFormatOnSave),
    PaletteCommand("Font Size: Larger", "") { vm.changeFontSize(1f) },
    PaletteCommand("Font Size: Smaller", "") { vm.changeFontSize(-1f) },
    PaletteCommand("Clear Output", "", vm::clearOutput),
    PaletteCommand("Restore Starter Lessons", "", vm::restoreLessons),
    PaletteCommand("Settings…", "", onSettings),
    PaletteCommand("Connect Termux…", "", onConnect),
)
