package com.pypocket.ide

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import java.io.File

/**
 * Stores .py scripts in the app's private storage (/data/data/<app>/files/scripts).
 * Scripts also run with this folder as the working directory, so a script can
 * read/write data files next to itself (e.g. pd.read_csv("data.csv")).
 */
class ScriptRepository(private val context: Context) {

    val dir: File = File(context.filesDir, "scripts").apply { mkdirs() }
    private val starterMarker = File(dir, ".starters_v1")

    /** Copies the bundled lesson files once. If [force], restores any missing ones. */
    fun installStarters(force: Boolean = false) {
        if (starterMarker.exists() && !force) return
        val names = context.assets.list("starters") ?: emptyArray()
        for (name in names) {
            val target = File(dir, name)
            if (!target.exists()) {
                context.assets.open("starters/$name").use { input ->
                    target.outputStream().use { input.copyTo(it) }
                }
            }
        }
        starterMarker.writeText("installed")
    }

    fun list(): List<String> =
        dir.listFiles { f -> f.isFile && f.name.endsWith(".py") }
            ?.map { it.name }
            ?.sortedWith(String.CASE_INSENSITIVE_ORDER)
            ?: emptyList()

    fun exists(name: String) = File(dir, name).exists()

    fun read(name: String): String = File(dir, name).readText()

    fun write(name: String, text: String) = File(dir, name).writeText(text)

    fun delete(name: String) = File(dir, name).delete()

    fun rename(from: String, to: String): Boolean {
        val target = File(dir, to)
        return !target.exists() && File(dir, from).renameTo(target)
    }

    /** Reads a file picked with the system file picker; returns (name, text). */
    fun importFrom(uri: Uri): Pair<String, String> {
        val text = context.contentResolver.openInputStream(uri)?.use {
            it.bufferedReader().readText()
        } ?: throw IllegalStateException("Could not open file")
        var name = "imported.py"
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
            ?.use { c -> if (c.moveToFirst()) c.getString(0)?.let { name = it } }
        return uniqueName(sanitize(name)) to text
    }

    /** Free name like "x.py", "x_2.py", "x_3.py"… */
    fun uniqueName(name: String): String {
        if (!exists(name)) return name
        val base = name.removeSuffix(".py")
        var i = 2
        while (exists("${base}_$i.py")) i++
        return "${base}_$i.py"
    }

    companion object {
        /** Turns user input into a safe "something.py" file name. */
        fun sanitize(raw: String): String {
            var n = raw.trim().replace(Regex("[^A-Za-z0-9_.\\-]"), "_").trim('.')
            if (n.isEmpty()) n = "script"
            if (!n.endsWith(".py")) n = n.substringBeforeLast(".txt") + ".py"
            return n
        }
    }
}
