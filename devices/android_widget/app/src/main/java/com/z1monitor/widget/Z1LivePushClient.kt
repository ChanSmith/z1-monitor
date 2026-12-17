package com.z1monitor.widget

import android.content.Context
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.SocketTimeoutException
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Lightweight, zero-dependency Server-Sent Events (`GET /api/monitor/events`) client
 * for foreground `MainActivity` live push over both Local LAN HTTP and Remote Pinned-TLS HTTPS.
 * Automatically reconnects after a server restart so cold-start job pairing appears immediately.
 */
class Z1SseStreamClient(
    private val appContext: Context,
    private val onSummary: (Z1SummarySnapshot) -> Unit,
) {
    private val running = AtomicBoolean(false)
    @Volatile
    private var workerThread: Thread? = null
    @Volatile
    private var activeConn: HttpURLConnection? = null

    fun start() {
        if (!running.compareAndSet(false, true)) return
        val t = Thread({ runLoop() }, "z1-sse-push").apply {
            isDaemon = true
        }
        workerThread = t
        t.start()
    }

    fun stop() {
        running.set(false)
        try {
            activeConn?.disconnect()
        } catch (_: Exception) {
        }
        activeConn = null
        try {
            workerThread?.interrupt()
        } catch (_: Exception) {
        }
        workerThread = null
    }

    fun reconnectNow() {
        if (!running.get()) {
            start()
            return
        }
        try {
            activeConn?.disconnect()
        } catch (_: Exception) {
        }
        try {
            workerThread?.interrupt()
        } catch (_: Exception) {
        }
    }

    private fun runLoop() {
        var backoffMs = 1500L
        while (running.get()) {
            if (!Z1SummaryClient.isNetworkConnected(appContext)) {
                sleepQuietly(3000L)
                continue
            }
            var conn: HttpURLConnection? = null
            try {
                val opened = Z1SummaryClient.openEventsStream(appContext)
                if (opened == null) {
                    sleepQuietly(backoffMs)
                    backoffMs = (backoffMs * 2L).coerceAtMost(10_000L)
                    continue
                }
                conn = opened.conn
                activeConn = conn
                val viaRemote = opened.viaRemote
                val endpoint = opened.sourceEndpoint
                val onWifi = Z1SummaryClient.isOnWifi(appContext)

                val code = conn.responseCode
                if (code == 401 && viaRemote) {
                    Z1Prefs.clearToken(appContext)
                    sleepQuietly(1000L)
                    continue
                }
                if (code !in 200..299) {
                    sleepQuietly(backoffMs)
                    backoffMs = (backoffMs * 2L).coerceAtMost(10_000L)
                    continue
                }

                backoffMs = 1500L
                BufferedReader(InputStreamReader(conn.inputStream, Charsets.UTF_8)).use { reader ->
                    while (running.get()) {
                        val line = reader.readLine() ?: break
                        if (line.startsWith("data:")) {
                            val jsonStr = line.substring(5).trim()
                            if (jsonStr.startsWith("{")) {
                                val nowMs = System.currentTimeMillis()
                                val snap = Z1SummaryClient.parseSummary(
                                    body = jsonStr,
                                    viaRemote = viaRemote,
                                    fetchedAtMs = nowMs,
                                    sourceEndpoint = endpoint,
                                )
                                Z1Prefs.recordSuccessfulFetch(
                                    context = appContext,
                                    rawJson = jsonStr,
                                    viaRemote = viaRemote,
                                    sourceEndpoint = endpoint,
                                    nowMs = nowMs,
                                    onWifi = onWifi,
                                )
                                onSummary(snap)
                            }
                        }
                    }
                }
            } catch (_: InterruptedException) {
                // Nudged to reconnect immediately (e.g. manual refresh tap or UDP wakeup)
                backoffMs = 1500L
            } catch (_: Exception) {
                if (running.get()) {
                    sleepQuietly(backoffMs)
                    backoffMs = (backoffMs * 2L).coerceAtMost(10_000L)
                }
            } finally {
                try {
                    conn?.disconnect()
                } catch (_: Exception) {
                }
                if (activeConn === conn) {
                    activeConn = null
                }
            }
        }
    }

    private fun sleepQuietly(ms: Long) {
        if (!running.get()) return
        try {
            Thread.sleep(ms)
        } catch (_: InterruptedException) {
        }
    }
}

/**
 * Passive UDP :8422 big-change push listener for LAN wakeups (server restart, job loaded,
 * tool swap, scheduled pause, state changes). Dedupes `(boot, seq)` and immediately notifies
 * whenever the server restarts with a fresh `boot` id or advances `seq`.
 */
class Z1UdpPushListener(
    private val port: Int = DEFAULT_NOTIFY_PORT,
    private val onEvent: (reason: String, bootId: String, seq: Long) -> Unit,
) {
    private val running = AtomicBoolean(false)
    @Volatile
    private var socket: DatagramSocket? = null
    @Volatile
    private var workerThread: Thread? = null
    private var lastBootId: String = ""
    private var lastSeq: Long = -1L

    fun start() {
        if (!running.compareAndSet(false, true)) return
        val t = Thread({ runLoop() }, "z1-udp-notify").apply {
            isDaemon = true
        }
        workerThread = t
        t.start()
    }

    fun stop() {
        running.set(false)
        try {
            socket?.close()
        } catch (_: Exception) {
        }
        socket = null
        try {
            workerThread?.interrupt()
        } catch (_: Exception) {
        }
        workerThread = null
    }

    private fun runLoop() {
        val buf = ByteArray(512)
        while (running.get()) {
            var sock: DatagramSocket? = null
            try {
                sock = DatagramSocket(null).apply {
                    reuseAddress = true
                    broadcast = true
                    soTimeout = 2000
                    bind(InetSocketAddress(port))
                }
                socket = sock
                val pkt = DatagramPacket(buf, buf.size)
                while (running.get()) {
                    try {
                        pkt.length = buf.size
                        sock.receive(pkt)
                        val text = String(pkt.data, pkt.offset, pkt.length, Charsets.UTF_8).trim()
                        val parsed = parseNotifyPacket(text) ?: continue
                        val (boot, seq, reason) = parsed
                        if (shouldAcceptEvent(lastBootId, lastSeq, boot, seq)) {
                            lastBootId = boot
                            lastSeq = seq
                            onEvent(reason, boot, seq)
                        }
                    } catch (_: SocketTimeoutException) {
                        // Normal periodic wakeup to check `running`
                    }
                }
            } catch (_: Exception) {
                if (running.get()) {
                    try {
                        Thread.sleep(3000L)
                    } catch (_: InterruptedException) {
                    }
                }
            } finally {
                try {
                    sock?.close()
                } catch (_: Exception) {
                }
                if (socket === sock) {
                    socket = null
                }
            }
        }
    }

    companion object {
        const val DEFAULT_NOTIFY_PORT = 8422

        fun parseNotifyPacket(raw: String): Triple<String, Long, String>? {
            if (!raw.startsWith("{")) return null
            return try {
                val obj = JSONObject(raw)
                if (obj.optInt("z1_event", 0) != 1) return null
                val boot = obj.optString("boot", "").trim()
                val seq = obj.optLong("seq", -1L)
                val reason = obj.optString("reason", "update").trim().ifEmpty { "update" }
                if (boot.isEmpty() || seq < 0L) return null
                Triple(boot, seq, reason)
            } catch (_: Exception) {
                null
            }
        }

        fun shouldAcceptEvent(prevBoot: String, prevSeq: Long, boot: String, seq: Long): Boolean {
            if (boot.isEmpty() || seq < 0L) return false
            if (prevBoot.isEmpty() || boot != prevBoot) return true
            return seq > prevSeq
        }
    }
}
