package com.pypocket.ide.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Code
import androidx.compose.material.icons.filled.CreateNewFolder
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.FolderOpen
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.NoteAdd
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.TableChart
import androidx.compose.material.icons.filled.UnfoldLess
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.pypocket.ide.FileNode

/** What the explorer asks the screen to do. */
class ExplorerActions(
    val onToggle: (String) -> Unit,
    val onOpen: (String) -> Unit,
    val onRun: (String) -> Unit,
    val onNewFile: (dir: String) -> Unit,
    val onNewFolder: (dir: String) -> Unit,
    val onRename: (String) -> Unit,
    val onDelete: (String) -> Unit,
    val onTerminalHere: (dir: String) -> Unit,
    val onRefresh: () -> Unit,
    val onCollapse: () -> Unit,
    val onImport: (dir: String) -> Unit,
)

/** VS Code-style file explorer: folders expand inline, ⋮ (or long-press) for actions. */
@Composable
fun ExplorerPanel(
    nodes: List<FileNode>,
    expanded: Set<String>,
    current: String,
    workspaceLabel: String,
    actions: ExplorerActions,
    modifier: Modifier = Modifier,
) {
    Column(modifier.fillMaxHeight().background(IdeColors.surface)) {
        Row(
            Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp, top = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("EXPLORER", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = IdeColors.text)
                Text(workspaceLabel, fontSize = 11.sp, color = IdeColors.dim, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            IconButton(onClick = { actions.onNewFile("") }) { Icon(Icons.Filled.NoteAdd, "New file", tint = IdeColors.accent) }
            IconButton(onClick = { actions.onNewFolder("") }) { Icon(Icons.Filled.CreateNewFolder, "New folder", tint = IdeColors.accent) }
            IconButton(onClick = actions.onRefresh) { Icon(Icons.Filled.Refresh, "Refresh", tint = IdeColors.dim) }
            IconButton(onClick = actions.onCollapse) { Icon(Icons.Filled.UnfoldLess, "Collapse folders", tint = IdeColors.dim) }
        }
        Text(
            "Tap a folder to open it · ⋮ or long-press for more",
            fontSize = 11.sp, color = IdeColors.dim,
            modifier = Modifier.padding(start = 16.dp, bottom = 6.dp),
        )
        HorizontalDivider(color = IdeColors.surfaceHigh)
        if (nodes.isEmpty()) {
            Text(
                "No files yet. Tap the + file icon to create one.",
                color = IdeColors.dim, fontSize = 14.sp, modifier = Modifier.padding(16.dp),
            )
        }
        LazyColumn(Modifier.fillMaxSize()) {
            items(nodes, key = { it.path }) { node ->
                TreeRow(node, node.isDir && node.path in expanded, node.path == current, actions)
            }
            item { Spacer(Modifier.height(80.dp)) }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun TreeRow(node: FileNode, isOpen: Boolean, selected: Boolean, actions: ExplorerActions) {
    var menu by remember { mutableStateOf(false) }
    Box {
        Row(
            Modifier
                .fillMaxWidth()
                .background(if (selected) IdeColors.surfaceHigh else Color.Transparent)
                .combinedClickable(
                    onClick = { if (node.isDir) actions.onToggle(node.path) else actions.onOpen(node.path) },
                    onLongClick = { menu = true },
                )
                .padding(start = (8 + node.depth * 16).dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (node.isDir) {
                Icon(
                    Icons.Filled.KeyboardArrowDown, null, tint = IdeColors.dim,
                    modifier = Modifier.size(18.dp).rotate(if (isOpen) 0f else -90f),
                )
            } else {
                Spacer(Modifier.width(18.dp))
            }
            val (icon, tint) = iconFor(node, isOpen)
            Icon(icon, null, tint = tint, modifier = Modifier.size(20.dp))
            Text(
                node.name,
                fontFamily = FontFamily.Monospace,
                fontSize = 14.sp,
                color = if (selected) IdeColors.accent else IdeColors.text,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(horizontal = 8.dp, vertical = 10.dp),
            )
            IconButton(onClick = { menu = true }, modifier = Modifier.size(36.dp)) {
                Icon(Icons.Filled.MoreVert, "Actions for ${node.name}", tint = IdeColors.dim, modifier = Modifier.size(18.dp))
            }
        }
        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            if (node.isDir) {
                DropdownMenuItem(text = { Text("New file here") }, onClick = { menu = false; actions.onNewFile(node.path) })
                DropdownMenuItem(text = { Text("New folder here") }, onClick = { menu = false; actions.onNewFolder(node.path) })
                DropdownMenuItem(text = { Text("Import file here…") }, onClick = { menu = false; actions.onImport(node.path) })
                DropdownMenuItem(text = { Text("Open in terminal") }, onClick = { menu = false; actions.onTerminalHere(node.path) })
            } else {
                DropdownMenuItem(text = { Text("Open") }, onClick = { menu = false; actions.onOpen(node.path) })
                if (node.name.endsWith(".py")) {
                    DropdownMenuItem(text = { Text("▶ Run") }, onClick = { menu = false; actions.onRun(node.path) })
                }
            }
            HorizontalDivider()
            DropdownMenuItem(text = { Text("Rename") }, onClick = { menu = false; actions.onRename(node.path) })
            DropdownMenuItem(text = { Text("Delete", color = IdeColors.error) }, onClick = { menu = false; actions.onDelete(node.path) })
        }
    }
}

private fun iconFor(node: FileNode, isOpen: Boolean): Pair<ImageVector, Color> {
    if (node.isDir) return (if (isOpen) Icons.Filled.FolderOpen else Icons.Filled.Folder) to IdeColors.className
    return when (node.name.substringAfterLast('.', "").lowercase()) {
        "py" -> Icons.Filled.Code to IdeColors.accent
        "csv", "tsv", "xlsx" -> Icons.Filled.TableChart to IdeColors.run
        "png", "jpg", "jpeg", "gif", "webp" -> Icons.Filled.Image to IdeColors.decorator
        else -> Icons.Filled.Description to IdeColors.dim
    }
}

/** Open editors as tabs: tap to switch, × to close. */
@Composable
fun EditorTabs(
    tabs: List<String>,
    current: String,
    dirty: Boolean,
    onSelect: (String) -> Unit,
    onClose: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (tabs.isEmpty()) return
    Row(
        modifier
            .fillMaxWidth()
            .background(IdeColors.gutter)
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = 4.dp, vertical = 3.dp),
        horizontalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        for (path in tabs) {
            val active = path == current
            Row(
                Modifier
                    .height(32.dp)
                    .clip(RoundedCornerShape(topStart = 6.dp, topEnd = 6.dp))
                    .background(if (active) IdeColors.background else IdeColors.surface)
                    .clickable { onSelect(path) }
                    .padding(start = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    path.substringAfterLast('/') + if (active && dirty) " •" else "",
                    fontFamily = FontFamily.Monospace,
                    fontSize = 13.sp,
                    color = if (active) IdeColors.text else IdeColors.dim,
                    maxLines = 1,
                )
                Box(
                    Modifier.size(30.dp).clickable { onClose(path) },
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(Icons.Filled.Close, "Close ${path.substringAfterLast('/')}", tint = IdeColors.dim, modifier = Modifier.size(14.dp))
                }
            }
        }
    }
}
