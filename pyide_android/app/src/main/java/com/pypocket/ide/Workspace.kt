package com.pypocket.ide

import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.OpenableColumns
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import java.io.File

/** One row of the explorer tree. [path] is relative to the workspace root, '/'-separated. */
data class FileNode(val path: String, val name: String, val isDir: Boolean, val depth: Int)

/** Something outside the ViewModel (Termux, the terminal) changed files on disk. */
sealed class WorkspaceEvent {
    data class Changed(val path: String?) : WorkspaceEvent()
    data class Open(val path: String) : WorkspaceEvent()
}

/**
 * The project folder: any files and sub-folders, like VS Code's explorer.
 *
 * It lives either in the app's private storage (default, always works) or in
 * shared storage at /sdcard/PyPocket (needs "All files access"), where Termux
 * can reach the same files through ~/storage/shared/PyPocket.
 *
 * All paths are relative to [root]; [resolve] refuses anything that escapes it.
 */
class Workspace private constructor(private val context: Context) {

    private val prefs = context.getSharedPreferences("pypocket", Context.MODE_PRIVATE)

    val privateRoot: File = File(context.filesDir, "scripts").apply { mkdirs() }
    val sharedRoot: File = File(Environment.getExternalStorageDirectory(), "PyPocket")

    /** True when files are kept in /sdcard/PyPocket. */
    val usesShared: Boolean
        get() = prefs.getBoolean("shared_workspace", false) && canUseShared()

    val root: File
        get() = if (usesShared) sharedRoot.apply { mkdirs() } else privateRoot

    /** Shown in the UI and to Termux users. */
    val rootLabel: String
        get() = if (usesShared) "Internal storage/PyPocket" else "App storage (private)"

    fun canUseShared(): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) Environment.isExternalStorageManager() else true

    /**
     * Switches between private and shared storage. Moving to shared copies every
     * private file that isn't there yet (nothing is deleted on either side).
     */
    fun setShared(shared: Boolean): Boolean {
        if (shared && !canUseShared()) return false
        if (shared) {
            sharedRoot.mkdirs()
            privateRoot.walkTopDown().forEach { src ->
                val rel = src.relativeTo(privateRoot).path
                if (rel.isEmpty() || rel.startsWith(".starters")) return@forEach
                val dst = File(sharedRoot, rel)
                if (src.isDirectory) dst.mkdirs()
                else if (!dst.exists()) runCatching { src.copyTo(dst) }
            }
        }
        prefs.edit().putBoolean("shared_workspace", shared).apply()
        emit(WorkspaceEvent.Changed(null))
        return true
    }

    // ---------------------------------------------------------------------
    // Paths
    // ---------------------------------------------------------------------
    /** Workspace-relative path -> File, or an exception if it leaves the root. */
    fun resolve(rel: String): File {
        val clean = normalize(rel)
        val base = root.canonicalFile
        val f = if (clean.isEmpty()) base else File(base, clean).canonicalFile
        require(f.path == base.path || f.path.startsWith(base.path + File.separator)) {
            "Path is outside the workspace: $rel"
        }
        return f
    }

    /** Absolute File -> workspace-relative path (null if outside). */
    fun relative(file: File): String? {
        val base = root.canonicalFile.path
        val p = runCatching { file.canonicalFile.path }.getOrNull() ?: return null
        return when {
            p == base -> ""
            p.startsWith(base + File.separator) -> p.substring(base.length + 1).replace(File.separatorChar, '/')
            else -> null
        }
    }

    // ---------------------------------------------------------------------
    // Tree + file operations
    // ---------------------------------------------------------------------
    /** Flattened tree of the folders in [expanded] (folders first, then files, A-Z). */
    fun tree(expanded: Set<String>): List<FileNode> {
        val out = ArrayList<FileNode>()
        fun walk(dir: File, prefix: String, depth: Int) {
            val kids = dir.listFiles()?.filter { !it.name.startsWith(".") } ?: return
            val sorted = kids.sortedWith(compareBy<File>({ !it.isDirectory }, { it.name.lowercase() }))
            for (f in sorted) {
                val path = if (prefix.isEmpty()) f.name else "$prefix/${f.name}"
                out.add(FileNode(path, f.name, f.isDirectory, depth))
                if (f.isDirectory && path in expanded) walk(f, path, depth + 1)
            }
        }
        walk(root, "", 0)
        return out
    }

    /** Every file (not folder) under [dir], relative to the root, with size and mtime. */
    fun listRecursive(dir: String = ""): List<Triple<String, Long, Long>> {
        val base = resolve(dir)
        if (!base.isDirectory) return emptyList()
        return base.walkTopDown()
            .filter { it.isFile && relative(it)?.split('/')?.none { s -> s.startsWith(".") } == true }
            .mapNotNull { f -> relative(f)?.let { Triple(it, f.length(), f.lastModified()) } }
            .toList()
    }

    fun exists(rel: String) = runCatching { resolve(rel).exists() }.getOrDefault(false)
    fun isDir(rel: String) = runCatching { resolve(rel).isDirectory }.getOrDefault(false)

    fun read(rel: String): String = resolve(rel).readText()

    fun write(rel: String, text: String) {
        val f = resolve(rel)
        f.parentFile?.mkdirs()
        f.writeText(text)
    }

    fun writeBytes(rel: String, bytes: ByteArray) {
        val f = resolve(rel)
        f.parentFile?.mkdirs()
        f.writeBytes(bytes)
    }

    fun mkdir(rel: String): Boolean = resolve(rel).let { it.isDirectory || it.mkdirs() }

    /** Deletes a file, or a folder with everything inside it. */
    fun delete(rel: String): Boolean {
        val f = resolve(rel)
        if (f == root.canonicalFile) return false
        return f.deleteRecursively()
    }

    fun rename(from: String, to: String): Boolean {
        val src = resolve(from)
        val dst = resolve(to)
        if (!src.exists() || dst.exists()) return false
        dst.parentFile?.mkdirs()
        return src.renameTo(dst)
    }

    /** Free name in [dir] like "x.py", "x_2.py", "x_3.py"… */
    fun uniquePath(dir: String, name: String): String {
        fun join(n: String) = if (dir.isEmpty()) n else "$dir/$n"
        if (!exists(join(name))) return join(name)
        val dot = name.lastIndexOf('.')
        val base = if (dot > 0) name.substring(0, dot) else name
        val ext = if (dot > 0) name.substring(dot) else ""
        var i = 2
        while (exists(join("${base}_$i$ext"))) i++
        return join("${base}_$i$ext")
    }

    /** Reads a file picked with the system picker; returns (name, text). */
    fun importFrom(uri: Uri): Pair<String, String> {
        val text = context.contentResolver.openInputStream(uri)?.use {
            it.bufferedReader().readText()
        } ?: throw IllegalStateException("Could not open file")
        var name = "imported.py"
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
            ?.use { c -> if (c.moveToFirst()) c.getString(0)?.let { name = it } }
        return sanitizeName(name, defaultExt = "") to text
    }

    /** Copies the bundled lesson files once into lessons/. If [force], restores missing ones. */
    fun installStarters(force: Boolean = false) {
        val marker = File(privateRoot, ".starters_v1")
        if (marker.exists() && !force) return
        val names = context.assets.list("starters") ?: emptyArray()
        // Old versions kept lessons at the top level: leave those where they are.
        val legacy = names.any { File(privateRoot, it).exists() } && !force
        val dir = if (legacy) "" else "lessons"
        for (name in names) {
            val rel = if (dir.isEmpty()) name else "$dir/$name"
            val target = runCatching { resolve(rel) }.getOrNull() ?: continue
            if (!target.exists()) {
                target.parentFile?.mkdirs()
                context.assets.open("starters/$name").use { input ->
                    target.outputStream().use { input.copyTo(it) }
                }
            }
        }
        marker.writeText("installed")
    }

    // ---------------------------------------------------------------------
    // Change notifications (Termux server, terminal -> UI)
    // ---------------------------------------------------------------------
    private val _events = MutableSharedFlow<WorkspaceEvent>(extraBufferCapacity = 64)
    val events: SharedFlow<WorkspaceEvent> = _events

    fun emit(e: WorkspaceEvent) {
        _events.tryEmit(e)
    }

    companion object {
        @Volatile private var instance: Workspace? = null

        fun get(context: Context): Workspace =
            instance ?: synchronized(this) {
                instance ?: Workspace(context.applicationContext).also { instance = it }
            }

        /** "a\\b/./c/" -> "a/b/c"; strips leading slashes. */
        fun normalize(rel: String): String =
            rel.replace('\\', '/').split('/').filter { it.isNotEmpty() && it != "." }.joinToString("/")

        /** Safe file/folder name: letters, digits, _ . - and space. Adds [defaultExt] if none. */
        fun sanitizeName(raw: String, defaultExt: String = ".py"): String {
            var n = raw.trim().replace(Regex("[^A-Za-z0-9_.\\- ]"), "_").trim('.', ' ')
            if (n.isEmpty()) n = "untitled"
            if (defaultExt.isNotEmpty() && !n.contains('.')) n += defaultExt
            return n
        }

        fun parentOf(path: String): String = path.substringBeforeLast('/', "")
        fun nameOf(path: String): String = path.substringAfterLast('/')
    }
}
