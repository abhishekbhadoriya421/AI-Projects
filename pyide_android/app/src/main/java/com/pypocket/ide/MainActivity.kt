package com.pypocket.ide

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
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
import androidx.compose.material.icons.filled.FolderOpen
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Save
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pypocket.ide.ui.CodeEditor
import com.pypocket.ide.ui.ConfirmDeleteDialog
import com.pypocket.ide.ui.FilesDialog
import com.pypocket.ide.ui.IdeColors
import com.pypocket.ide.ui.NameDialog
import com.pypocket.ide.ui.OutputPanel
import com.pypocket.ide.ui.PyPocketTheme
import com.pypocket.ide.ui.SuggestionBar
import com.pypocket.ide.ui.SymbolBar

class MainActivity : ComponentActivity() {

    private val vm: IdeViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            PyPocketTheme {
                IdeScreen(vm, onShare = ::shareScript)
            }
        }
    }

    override fun onPause() {
        super.onPause()
        vm.save(silent = true) // never lose work when switching apps
    }

    private fun shareScript() {
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_SUBJECT, vm.currentFile)
            putExtra(Intent.EXTRA_TEXT, vm.editor.text)
        }
        startActivity(Intent.createChooser(send, "Share ${vm.currentFile}"))
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun IdeScreen(vm: IdeViewModel, onShare: () -> Unit) {
    val snackbar = remember { SnackbarHostState() }
    var showFiles by remember { mutableStateOf(false) }
    var showNew by remember { mutableStateOf(false) }
    var renameTarget by remember { mutableStateOf<String?>(null) }
    var deleteTarget by remember { mutableStateOf<String?>(null) }
    var menuOpen by remember { mutableStateOf(false) }

    val importer = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) vm.importFile(uri)
    }

    LaunchedEffect(vm.message) {
        vm.message?.let {
            snackbar.showSnackbar(it)
            vm.message = null
        }
    }

    Scaffold(
        containerColor = IdeColors.background,
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = {
            TopAppBar(
                colors = TopAppBarDefaults.topAppBarColors(containerColor = IdeColors.surface),
                navigationIcon = {
                    IconButton(onClick = { vm.refreshFiles(); showFiles = true }) {
                        Icon(Icons.Filled.FolderOpen, "Files", tint = IdeColors.accent)
                    }
                },
                title = {
                    Column {
                        Text(
                            vm.currentFile + if (vm.dirty) " •" else "",
                            fontFamily = FontFamily.Monospace,
                            fontSize = 16.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            vm.status,
                            fontSize = 11.sp,
                            color = IdeColors.dim,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                },
                actions = {
                    IconButton(onClick = vm::undo, enabled = vm.canUndo) {
                        Icon(Icons.AutoMirrored.Filled.Undo, "Undo")
                    }
                    IconButton(onClick = vm::redo, enabled = vm.canRedo) {
                        Icon(Icons.AutoMirrored.Filled.Redo, "Redo")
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
                            DropdownMenuItem(text = { Text("New file") }, onClick = { menuOpen = false; showNew = true })
                            DropdownMenuItem(text = { Text("Import .py file…") }, onClick = {
                                menuOpen = false
                                importer.launch(arrayOf("text/*", "application/octet-stream", "application/x-python"))
                            })
                            DropdownMenuItem(text = { Text("Share / export script") }, onClick = { menuOpen = false; onShare() })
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
            }
            Box(Modifier.weight(1f)) {
                if (vm.selectedTab == 0) {
                    CodeEditor(
                        value = vm.editor,
                        onValueChange = vm::onEditorChange,
                        fontSize = vm.fontSize,
                        errorLine = vm.errorLine,
                    )
                } else {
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
            }
            if (vm.selectedTab == 0) {
                SuggestionBar(completion = vm.completion, onPick = vm::pickSuggestion)
                SymbolBar(onKey = vm::insertSymbol)
            }
        }
    }

    if (showFiles) {
        FilesDialog(
            files = vm.files,
            current = vm.currentFile,
            onOpen = { vm.openFile(it); showFiles = false },
            onNew = { showFiles = false; showNew = true },
            onImport = {
                showFiles = false
                importer.launch(arrayOf("text/*", "application/octet-stream", "application/x-python"))
            },
            onRename = { renameTarget = it },
            onDelete = { deleteTarget = it },
            onDismiss = { showFiles = false },
        )
    }
    if (showNew) {
        NameDialog(
            title = "New script",
            initial = "my_script.py",
            confirmLabel = "Create",
            onConfirm = { vm.newFile(it); showNew = false },
            onDismiss = { showNew = false },
        )
    }
    renameTarget?.let { target ->
        NameDialog(
            title = "Rename $target",
            initial = target,
            confirmLabel = "Rename",
            onConfirm = { vm.renameFile(target, it); renameTarget = null },
            onDismiss = { renameTarget = null },
        )
    }
    deleteTarget?.let { target ->
        ConfirmDeleteDialog(
            name = target,
            onConfirm = { vm.deleteFile(target); deleteTarget = null },
            onDismiss = { deleteTarget = null },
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
