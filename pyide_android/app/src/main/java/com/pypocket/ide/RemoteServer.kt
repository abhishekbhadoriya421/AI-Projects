package com.pypocket.ide

import android.content.Context
import kotlinx.coroutines.runBlocking
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import java.net.URLDecoder
import java.security.SecureRandom
import java.util.Locale
import kotlin.concurrent.thread

/**
 * Tiny HTTP server on 127.0.0.1 so Termux (same phone) can use the app:
 * list/read/write files in the workspace and run scripts with the app's Python.
 *
 * Only reachable from this phone (bound to localhost), and every request except
 * GET /client must carry the secret token shown in the app (header X-Token),
 * because any other app on the phone could also talk to localhost.
 */
class RemoteServer(private val context: Context, val port: Int = DEFAULT_PORT) {

    private val ws = Workspace.get(context)
    private val engine = PythonEngine.get(context)
    @Volatile private var server: ServerSocket? = null

    val token: String get() = tokenFor(context)

    /** Starts listening; throws if the port is taken. */
    fun start() {
        val s = ServerSocket(port, 16, InetAddress.getByName("127.0.0.1"))
        server = s
        thread(name = "pypocket-server", isDaemon = true) {
            while (!s.isClosed) {
                val client = try { s.accept() } catch (e: SocketException) { break }
                thread(name = "pypocket-conn", isDaemon = true) {
                    client.use { runCatching { handle(it) } }
                }
            }
        }
    }

    fun stop() {
        runCatching { server?.close() }
        server = null
    }

    // ---------------------------------------------------------------------
    // HTTP plumbing
    // ---------------------------------------------------------------------
    private class Request(
        val method: String,
        val path: String,
        val query: Map<String, List<String>>,
        val headers: Map<String, String>,
        val body: ByteArray,
    ) {
        fun q(name: String): String = query[name]?.firstOrNull() ?: ""
    }

    private class HttpError(val status: Int, message: String) : Exception(message)

    private fun handle(sock: Socket) {
        sock.soTimeout = 0
        val input = BufferedInputStream(sock.getInputStream())
        val out = sock.getOutputStream()
        val req = try {
            readRequest(input)
        } catch (e: Exception) {
            respond(out, 400, "bad request: ${e.message}\n"); return
        } ?: return

        if (req.path == "/client") {
            val script = context.assets.open("pypocket_client.sh").use { it.readBytes() }
            respond(out, 200, script, "text/x-shellscript")
            return
        }
        val given = req.headers["x-token"] ?: req.q("token")
        if (given != token) {
            respond(out, 401, "wrong or missing token. In the app: ⋮ → Termux connection shows it.\n"); return
        }
        try {
            route(req, out)
        } catch (e: HttpError) {
            respond(out, e.status, (e.message ?: "error") + "\n")
        } catch (e: IllegalArgumentException) {
            respond(out, 400, (e.message ?: "bad request") + "\n")
        } catch (e: Exception) {
            respond(out, 500, "error: $e\n")
        }
    }

    private fun readRequest(input: InputStream): Request? {
        val head = ByteArrayOutputStream()
        var matched = 0
        val endSeq = byteArrayOf(13, 10, 13, 10)
        while (matched < 4) {
            val b = input.read()
            if (b < 0) return null
            head.write(b)
            matched = if (b.toByte() == endSeq[matched]) matched + 1 else if (b == 13) 1 else 0
            if (head.size() > 64 * 1024) throw IllegalArgumentException("headers too large")
        }
        val lines = head.toString("UTF-8").split("\r\n")
        val parts = lines[0].split(" ")
        if (parts.size < 2) throw IllegalArgumentException("bad request line")
        val headers = HashMap<String, String>()
        for (l in lines.drop(1)) {
            val i = l.indexOf(':')
            if (i > 0) headers[l.substring(0, i).trim().lowercase(Locale.US)] = l.substring(i + 1).trim()
        }
        val target = parts[1]
        val path = target.substringBefore('?')
        val query = HashMap<String, MutableList<String>>()
        if ('?' in target) {
            for (kv in target.substringAfter('?').split('&')) {
                if (kv.isEmpty()) continue
                val k = decode(kv.substringBefore('='))
                val v = decode(kv.substringAfter('=', ""))
                query.getOrPut(k) { ArrayList() }.add(v)
            }
        }
        val len = headers["content-length"]?.toLongOrNull() ?: 0L
        if (len > MAX_BODY) throw IllegalArgumentException("body too large (max ${MAX_BODY / 1_000_000} MB)")
        val body = ByteArray(len.toInt())
        var read = 0
        while (read < body.size) {
            val n = input.read(body, read, body.size - read)
            if (n < 0) break
            read += n
        }
        return Request(parts[0].uppercase(Locale.US), path, query, headers, body)
    }

    private fun decode(s: String): String = URLDecoder.decode(s.replace("+", "%2B"), "UTF-8")

    private fun respond(out: OutputStream, status: Int, body: String) =
        respond(out, status, body.toByteArray(Charsets.UTF_8), "text/plain; charset=utf-8")

    private fun respond(out: OutputStream, status: Int, body: ByteArray, type: String) {
        val head = "HTTP/1.1 $status ${reason(status)}\r\n" +
            "Content-Type: $type\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n"
        runCatching {
            out.write(head.toByteArray(Charsets.UTF_8))
            out.write(body)
            out.flush()
        }
    }

    private fun reason(status: Int) = when (status) {
        200 -> "OK"; 400 -> "Bad Request"; 401 -> "Unauthorized"; 404 -> "Not Found"
        405 -> "Method Not Allowed"; 409 -> "Conflict"; else -> "Error"
    }

    // ---------------------------------------------------------------------
    // Endpoints
    // ---------------------------------------------------------------------
    private fun route(req: Request, out: OutputStream) {
        fun needPost() { if (req.method != "POST" && req.method != "PUT") throw HttpError(405, "use POST") }
        when (req.path) {
            "/ping" -> respond(
                out, 200,
                "PyPocket ${BuildConfig.VERSION_NAME} is connected\n" +
                    "workspace: ${ws.root.absolutePath}\n" +
                    "storage: ${ws.rootLabel}\n" +
                    "python: ${if (engine.isReady) "ready" else "starting"}\n",
            )
            "/ls" -> {
                val dir = ws.resolve(req.q("path"))
                if (!dir.isDirectory) throw HttpError(404, "not a folder: ${req.q("path")}")
                val rows = dir.listFiles()?.filter { !it.name.startsWith(".") }
                    ?.sortedWith(compareBy<File>({ !it.isDirectory }, { it.name.lowercase() }))
                    ?.joinToString("") { f -> if (f.isDirectory) "${f.name}/\n" else "${f.name}\n" } ?: ""
                respond(out, 200, rows)
            }
            "/tree" -> {
                val rel = req.q("path")
                if (!ws.isDir(rel)) throw HttpError(404, "not a folder: $rel")
                respond(out, 200, ws.listRecursive(rel).joinToString("") { (p, size, mtime) -> "$p\t$size\t$mtime\n" })
            }
            "/cat" -> {
                val f = ws.resolve(req.q("path"))
                if (!f.isFile) throw HttpError(404, "no such file: ${req.q("path")}")
                respond(out, 200, f.readBytes(), "application/octet-stream")
            }
            "/write" -> {
                needPost()
                val rel = Workspace.normalize(req.q("path"))
                if (rel.isEmpty()) throw HttpError(400, "path missing")
                if (ws.isDir(rel)) throw HttpError(409, "$rel is a folder")
                ws.writeBytes(rel, req.body)
                ws.emit(WorkspaceEvent.Changed(rel))
                respond(out, 200, "wrote $rel (${req.body.size} bytes)\n")
            }
            "/mkdir" -> {
                needPost()
                val rel = Workspace.normalize(req.q("path"))
                if (rel.isEmpty() || !ws.mkdir(rel)) throw HttpError(400, "could not create $rel")
                ws.emit(WorkspaceEvent.Changed(rel))
                respond(out, 200, "created $rel/\n")
            }
            "/rm" -> {
                needPost()
                val rel = Workspace.normalize(req.q("path"))
                if (rel.isEmpty()) throw HttpError(400, "refusing to delete the whole workspace")
                if (!ws.exists(rel)) throw HttpError(404, "no such file: $rel")
                ws.delete(rel)
                ws.emit(WorkspaceEvent.Changed(rel))
                respond(out, 200, "deleted $rel\n")
            }
            "/mv" -> {
                needPost()
                val from = Workspace.normalize(req.q("from"))
                val to = Workspace.normalize(req.q("to"))
                if (from.isEmpty() || to.isEmpty() || !ws.rename(from, to)) {
                    throw HttpError(409, "could not move $from to $to (missing source or target exists)")
                }
                ws.emit(WorkspaceEvent.Changed(null))
                respond(out, 200, "moved $from → $to\n")
            }
            "/open" -> {
                needPost()
                val rel = Workspace.normalize(req.q("path"))
                if (!ws.resolve(rel).isFile) throw HttpError(404, "no such file: $rel")
                ws.emit(WorkspaceEvent.Open(rel))
                respond(out, 200, "opened $rel in PyPocket\n")
            }
            "/run" -> {
                needPost()
                val rel = Workspace.normalize(req.q("path"))
                val f = ws.resolve(rel)
                if (!f.isFile) throw HttpError(404, "no such file: $rel")
                runStreaming(
                    out,
                    RunRequest(
                        code = f.readText(), filePath = f.absolutePath,
                        workDir = f.parentFile!!.absolutePath, root = ws.root.absolutePath,
                        argv = req.query["arg"] ?: emptyList(),
                        stdinText = req.body.toString(Charsets.UTF_8),
                    ),
                    plotName = f.nameWithoutExtension,
                )
            }
            "/exec" -> {
                needPost()
                runStreaming(
                    out,
                    RunRequest(
                        code = req.body.toString(Charsets.UTF_8),
                        filePath = File(ws.root, "<termux>").absolutePath,
                        workDir = ws.root.absolutePath, root = ws.root.absolutePath,
                    ),
                    plotName = "exec",
                )
            }
            else -> throw HttpError(404, "unknown endpoint ${req.path}")
        }
    }

    /** Streams the script's output to Termux as it is printed. */
    private fun runStreaming(out: OutputStream, req: RunRequest, plotName: String) {
        runBlocking { engine.start() }
        if (engine.busy) throw HttpError(409, "PyPocket is already running a script. Stop it in the app first.")
        out.write(
            ("HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n" +
                "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").toByteArray(Charsets.UTF_8),
        )
        out.flush()
        val sink = object : OutputSink {
            override fun write(text: String, isError: Boolean) {
                synchronized(out) {
                    runCatching {
                        out.write(text.toByteArray(Charsets.UTF_8))
                        out.flush()
                    }
                }
            }
        }
        val result = runBlocking { engine.run(req, sink) }
        if (result == null) {
            sink.write("PyPocket is busy with another script.\n", true); return
        }
        result.crash?.let { sink.write("[PyPocket internal error] $it\n", true) }
        result.images.forEachIndexed { i, png ->
            val rel = ws.uniquePath("plots", "${plotName}_${i + 1}.png")
            runCatching { ws.writeBytes(rel, png) }
                .onSuccess { sink.write("[plot saved: $rel]\n", false) }
        }
        if (result.images.isNotEmpty()) ws.emit(WorkspaceEvent.Changed("plots"))
        ws.emit(WorkspaceEvent.Changed(null))
        if (!result.ok) sink.write(String.format(Locale.US, "[exit 1 · %.2fs]\n", result.elapsedSeconds), true)
    }

    companion object {
        const val DEFAULT_PORT = 8765
        private const val MAX_BODY = 50_000_000L

        /** Random secret created on first use, kept in app preferences. */
        fun tokenFor(context: Context): String {
            val prefs = context.getSharedPreferences("pypocket", Context.MODE_PRIVATE)
            prefs.getString("server_token", null)?.let { return it }
            val bytes = ByteArray(12).also { SecureRandom().nextBytes(it) }
            val t = bytes.joinToString("") { "%02x".format(it) }
            prefs.edit().putString("server_token", t).apply()
            return t
        }

        fun resetToken(context: Context): String {
            context.getSharedPreferences("pypocket", Context.MODE_PRIVATE).edit().remove("server_token").apply()
            return tokenFor(context)
        }
    }
}
