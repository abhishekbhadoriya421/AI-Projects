package com.pypocket.ide.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun FilesDialog(
    files: List<String>,
    current: String,
    onOpen: (String) -> Unit,
    onNew: () -> Unit,
    onImport: () -> Unit,
    onRename: (String) -> Unit,
    onDelete: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Scripts") },
        text = {
            LazyColumn(Modifier.heightIn(max = 420.dp)) {
                items(files, key = { it }) { name ->
                    val selected = name == current
                    Row(
                        Modifier
                            .fillMaxWidth()
                            .background(if (selected) IdeColors.surfaceHigh else IdeColors.surface)
                            .clickable { onOpen(name) }
                            .padding(start = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Filled.Description, null, tint = IdeColors.accent)
                        Text(
                            name,
                            fontFamily = FontFamily.Monospace,
                            modifier = Modifier.weight(1f).padding(horizontal = 8.dp, vertical = 12.dp),
                        )
                        IconButton(onClick = { onRename(name) }) {
                            Icon(Icons.Filled.Edit, "Rename $name", tint = IdeColors.dim)
                        }
                        IconButton(onClick = { onDelete(name) }) {
                            Icon(Icons.Filled.Delete, "Delete $name", tint = IdeColors.error)
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onNew) { Text("New file") } },
        dismissButton = {
            Row {
                TextButton(onClick = onImport) { Text("Import…") }
                TextButton(onClick = onDismiss) { Text("Close") }
            }
        },
    )
}

/** Small dialog asking for a file name (used for New and Rename). */
@Composable
fun NameDialog(
    title: String,
    initial: String,
    confirmLabel: String,
    hint: String? = null,
    onConfirm: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    // Pre-select the part before the extension so typing replaces just the name.
    var value by remember {
        val dot = initial.lastIndexOf('.')
        mutableStateOf(TextFieldValue(initial, TextRange(0, if (dot > 0) dot else initial.length)))
    }
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { focus.requestFocus() }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
          Column {
            OutlinedTextField(
                value = value,
                onValueChange = { value = it },
                singleLine = true,
                keyboardOptions = KeyboardOptions(
                    capitalization = KeyboardCapitalization.None,
                    autoCorrectEnabled = false,
                ),
                modifier = Modifier.focusRequester(focus),
            )
            hint?.let { Text(it, color = IdeColors.dim, fontSize = 12.sp, modifier = Modifier.padding(top = 6.dp)) }
          }
        },
        confirmButton = {
            TextButton(
                onClick = { onConfirm(value.text) },
                enabled = value.text.isNotBlank(),
            ) { Text(confirmLabel) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
fun ConfirmDeleteDialog(name: String, isFolder: Boolean = false, onConfirm: () -> Unit, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Delete $name?") },
        text = { Text(if (isFolder) "The folder and everything inside it will be deleted. This can't be undone." else "This can't be undone.") },
        confirmButton = { TextButton(onClick = onConfirm) { Text("Delete", color = IdeColors.error) } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
