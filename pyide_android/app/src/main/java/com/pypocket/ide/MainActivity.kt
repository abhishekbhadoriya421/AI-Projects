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
import androidx.compose.material3.TabRow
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
import com.pypocket.ide.ui.CodeEditor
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
                                    onClick = { menuOpen = false; vm.save() },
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
                                DropdownMenuItem(text = { Text("Connect Termux…") }, onClick = { menuOpen = false; showConnect = true })
                                HorizontalDivider()
                                DropdownMenuItem(
                                    text = { Text(if (vm.suggestionsEnabled) "Turn code suggestions off" else "Turn code suggestions on") },
                                    onClick = { menuOpen = false; vm.toggleSuggestions() },
                                )
                                DropdownMenuItem(text = { Text("Font larger  A+") }, onClick = { vm.changeFontSize(1f) })
                                DropdownMenuItem(text = { Text("Font smaller  A−") }, onClick = { vm.changeFontSize(-1f) })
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
                    .imePadding(), // keeps the symbol bar glued to the top of the keyboard
            ) {
                TabRow(
                    selectedTabIndex = vm.selectedTab,
                    containerColor = IdeColors.surface,
                    contentColor = IdeColors.accent,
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
                                )
                            }
                        }
                        if (vm.currentFile.isNotEmpty()) {
                            SuggestionBar(completion = vm.completion, onPick = vm::pickSuggestion)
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
