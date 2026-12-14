package com.pypocket.ide.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * "Connect Termux" settings: the localhost link (run app Python from Termux)
 * and the shared folder (Termux and the app edit the same files).
 */
@Composable
fun ConnectDialog(
    serverOn: Boolean,
    serverError: String?,
    token: String,
    port: Int,
    sharedOn: Boolean,
    workspacePath: String,
    onServer: (Boolean) -> Unit,
    onShared: (Boolean) -> Unit,
    onNewToken: () -> Unit,
    onCopied: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val clipboard = LocalClipboardManager.current
    val setup = "pkg install -y curl && " +
        "curl -s http://127.0.0.1:$port/client > \$PREFIX/bin/pypocket && " +
        "chmod +x \$PREFIX/bin/pypocket && pypocket login $token"

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Connect Termux") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                // ---- 1. Link ---------------------------------------------------
                SwitchRow(
                    title = "Termux connection",
                    subtitle = if (serverOn) "On · 127.0.0.1:$port (this phone only)" else "Off",
                    checked = serverOn,
                    onChange = onServer,
                )
                serverError?.let { Text(it, color = IdeColors.error, fontSize = 12.sp) }
                Text(
                    "Lets Termux run your scripts with PyPocket's Python (numpy, pandas, sklearn, " +
                        "matplotlib) and copy files in and out. Stays on in the background with a notification.",
                    fontSize = 13.sp, color = IdeColors.dim,
                )
                if (serverOn) {
                    Spacer(Modifier.height(8.dp))
                    Text("1. In Termux, paste this once:", fontSize = 13.sp, fontWeight = FontWeight.Bold)
                    Code(setup)
                    Row {
                        OutlinedButton(onClick = {
                            clipboard.setText(AnnotatedString(setup)); onCopied("Setup command copied, paste it in Termux")
                        }) { Text("Copy setup command") }
                    }
                    Spacer(Modifier.height(6.dp))
                    Text("2. Then use it:", fontSize = 13.sp, fontWeight = FontWeight.Bold)
                    Code(
                        "pypocket ls\n" +
                            "pypocket run lessons/03_ml_intro.py\n" +
                            "pypocket push my_project        # folder → app\n" +
                            "pypocket pull my_project        # app → Termux\n" +
                            "pypocket run train.py < data.txt\n" +
                            "pypocket open notes.py          # opens in editor\n" +
                            "pypocket help",
                    )
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("Token: $token", fontFamily = FontFamily.Monospace, fontSize = 12.sp, modifier = Modifier.weight(1f))
                        TextButton(onClick = {
                            clipboard.setText(AnnotatedString(token)); onCopied("Token copied")
                        }) { Text("Copy") }
                        TextButton(onClick = onNewToken) { Text("New") }
                    }
                }

                HorizontalDivider(Modifier.padding(vertical = 12.dp))

                // ---- 2. Shared folder -------------------------------------------
                SwitchRow(
                    title = "Shared project folder",
                    subtitle = if (sharedOn) "Internal storage/PyPocket" else "Private app storage",
                    checked = sharedOn,
                    onChange = onShared,
                )
                Text(
                    "Keep your files in Internal storage/PyPocket so Termux (and file managers, git, " +
                        "other editors) work on the very same files. Needs \"All files access\" once. " +
                        "Your current files are copied over.",
                    fontSize = 13.sp, color = IdeColors.dim,
                )
                if (sharedOn) {
                    Spacer(Modifier.height(6.dp))
                    Text("In Termux:", fontSize = 13.sp, fontWeight = FontWeight.Bold)
                    Code("termux-setup-storage\ncd ~/storage/shared/PyPocket\nls")
                }
                Spacer(Modifier.height(6.dp))
                Text("Workspace: $workspacePath", fontSize = 11.sp, color = IdeColors.dim)
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Done") } },
    )
}

@Composable
private fun SwitchRow(title: String, subtitle: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(title, fontWeight = FontWeight.Bold)
            Text(subtitle, fontSize = 12.sp, color = IdeColors.dim)
        }
        Switch(checked = checked, onCheckedChange = onChange)
    }
}

@Composable
private fun Code(text: String) {
    Text(
        text,
        fontFamily = FontFamily.Monospace,
        fontSize = 12.sp,
        color = IdeColors.text,
        softWrap = false,
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp)
            .clip(RoundedCornerShape(6.dp))
            .background(IdeColors.background)
            .horizontalScroll(rememberScrollState())
            .padding(8.dp),
    )
}
