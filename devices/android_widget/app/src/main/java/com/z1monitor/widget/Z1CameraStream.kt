package com.z1monitor.widget

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Handler
import android.os.Looper
import android.util.AttributeSet
import android.widget.FrameLayout
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.net.HttpURLConnection
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference

enum class CameraStreamState {
    OFF,
    CONNECTING,
    LIVE,
    UNAVAILABLE,
}

object Z1CameraStream {
    const val ZOOM_2X_CROP = "160,120,320,240"
    const val MAX_JPEG_FRAME_BYTES = 2 * 1024 * 1024

    fun buildStreamUrl(
        baseUrl: String,
        enhance: Boolean,
        zoom2x: Boolean,
        fps: Int = 12,
        quality: Int = 75,
    ): String {
        val cleanBase = baseUrl.trim().trimEnd('/')
        val enhInt = if (enhance) 1 else 0
        val clampedFps = fps.coerceIn(1, 30)
        val clampedQ = quality.coerceIn(10, 95)
        val sb = StringBuilder()
        sb.append(cleanBase)
        sb.append("/api/monitor/camera/stream?w=0&h=0&q=")
        sb.append(clampedQ)
        sb.append("&fps=")
        sb.append(clampedFps)
        sb.append("&enhance=")
        sb.append(enhInt)
        if (zoom2x) {
            sb.append("&crop=")
            sb.append(ZOOM_2X_CROP)
        }
        return sb.toString()
    }
}

/**
 * Pure InputStream parser for `multipart/x-mixed-replace` MJPEG streams.
 * Supports both Content-Length fast-path and JPEG SOI (FF D8) .. EOI (FF D9) boundary scanning.
 */
class MjpegFrameReader(rawInput: InputStream) {
    private val input = if (rawInput is BufferedInputStream) {
        rawInput
    } else {
        BufferedInputStream(rawInput, 16 * 1024)
    }

    fun readNextFrame(isCancelled: () -> Boolean = { false }): ByteArray? {
        while (!isCancelled()) {
            val contentLength = readPartHeaders(isCancelled)
            if (contentLength == HEADER_EOF) return null

            if (contentLength > 0 && contentLength <= Z1CameraStream.MAX_JPEG_FRAME_BYTES) {
                val frame = readExactBytes(contentLength, isCancelled) ?: return null
                val trimmed = extractJpegSlice(frame)
                if (trimmed != null) return trimmed
                // If header length was off or part wasn't JPEG, continue to next part.
                continue
            }

            // Fallback: scan directly for JPEG SOI (0xFF 0xD8) .. EOI (0xFF 0xD9)
            val scanned = scanJpegFrame(isCancelled) ?: return null
            if (scanned.isNotEmpty()) return scanned
        }
        return null
    }

    private fun readPartHeaders(isCancelled: () -> Boolean): Int {
        var contentLength = -1
        var sawHeaderLine = false
        var lineCount = 0
        while (!isCancelled() && lineCount < 64) {
            val line = readAsciiLine(isCancelled) ?: return HEADER_EOF
            lineCount++
            if (line.isEmpty()) {
                if (sawHeaderLine) {
                    return contentLength
                }
                continue
            }
            if (line.startsWith("--")) {
                sawHeaderLine = true
                contentLength = -1
                continue
            }
            sawHeaderLine = true
            val colonIdx = line.indexOf(':')
            if (colonIdx > 0) {
                val key = line.substring(0, colonIdx).trim().lowercase(Locale.US)
                if (key == "content-length") {
                    val value = line.substring(colonIdx + 1).trim().toIntOrNull()
                    if (value != null && value > 0) {
                        contentLength = value
                    }
                }
            }
        }
        return if (isCancelled()) HEADER_EOF else contentLength
    }

    private fun readAsciiLine(isCancelled: () -> Boolean): String? {
        val sb = StringBuilder(64)
        var prevCr = false
        while (!isCancelled()) {
            val b = input.read()
            if (b == -1) {
                return if (sb.isEmpty()) null else sb.toString()
            }
            if (b == '\n'.code) {
                if (prevCr && sb.isNotEmpty()) {
                    sb.setLength(sb.length - 1)
                }
                return sb.toString()
            }
            prevCr = (b == '\r'.code)
            if (sb.length < 512) {
                sb.append(b.toChar())
            }
        }
        return null
    }

    private fun readExactBytes(length: Int, isCancelled: () -> Boolean): ByteArray? {
        val buf = ByteArray(length)
        var offset = 0
        while (offset < length && !isCancelled()) {
            val n = input.read(buf, offset, length - offset)
            if (n < 0) return null
            offset += n
        }
        return if (offset == length) buf else null
    }

    private fun scanJpegFrame(isCancelled: () -> Boolean): ByteArray? {
        var prev = -1
        while (!isCancelled()) {
            val b = input.read()
            if (b == -1) return null
            if (prev == 0xFF && b == 0xD8) {
                break
            }
            prev = b
        }
        if (isCancelled()) return null

        val out = ByteArrayOutputStream(32 * 1024)
        out.write(0xFF)
        out.write(0xD8)
        prev = -1
        while (!isCancelled() && out.size() < Z1CameraStream.MAX_JPEG_FRAME_BYTES) {
            val b = input.read()
            if (b == -1) return null
            out.write(b)
            if (prev == 0xFF && b == 0xD9) {
                return out.toByteArray()
            }
            prev = b
        }
        return null
    }

    companion object {
        private const val HEADER_EOF = Int.MIN_VALUE

        fun extractJpegSlice(raw: ByteArray): ByteArray? {
            if (raw.size < 4) return null
            var start = -1
            for (i in 0 until raw.size - 1) {
                if ((raw[i].toInt() and 0xFF) == 0xFF && (raw[i + 1].toInt() and 0xFF) == 0xD8) {
                    start = i
                    break
                }
            }
            if (start < 0) return null
            var end = -1
            for (i in raw.size - 2 downTo start + 2) {
                if ((raw[i].toInt() and 0xFF) == 0xFF && (raw[i + 1].toInt() and 0xFF) == 0xD9) {
                    end = i + 2
                    break
                }
            }
            if (end <= start) return null
            return if (start == 0 && end == raw.size) raw else raw.copyOfRange(start, end)
        }
    }
}

/**
 * 4:3 aspect-ratio container for the Enclosure Camera live video feed.
 */
class CameraAspectFrameLayout @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0,
) : FrameLayout(context, attrs, defStyleAttr) {
    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val width = MeasureSpec.getSize(widthMeasureSpec)
        if (width > 0) {
            val height = (width * 3) / 4
            val exactHeightSpec = MeasureSpec.makeMeasureSpec(height, MeasureSpec.EXACTLY)
            super.onMeasure(widthMeasureSpec, exactHeightSpec)
        } else {
            super.onMeasure(widthMeasureSpec, heightMeasureSpec)
        }
    }
}

/**
 * Lifecycle-safe MJPEG stream controller that connects over LAN HTTP or Remote Pinned-TLS + Bearer
 * Auth, decodes frames off the UI thread, and releases the HTTP socket immediately on stop/pause.
 */
class Z1CameraStreamController(
    private val appContext: Context,
    private val onStateChanged: (CameraStreamState, String?) -> Unit,
    private val onFrameDecoded: (Bitmap) -> Unit,
) {
    private val uiHandler = Handler(Looper.getMainLooper())
    private val disconnectExecutor = Executors.newSingleThreadExecutor()
    private val generation = AtomicLong(0L)
    private val isActive = AtomicBoolean(false)
    private val activeConn = AtomicReference<HttpURLConnection?>(null)
    private val activeThread = AtomicReference<Thread?>(null)
    private val pendingBitmap = AtomicReference<Bitmap?>(null)

    private val deliverFrameRunnable = Runnable {
        val bmp = pendingBitmap.getAndSet(null) ?: return@Runnable
        if (isActive.get()) {
            onFrameDecoded(bmp)
        }
    }

    fun start(enhance: Boolean, zoom2x: Boolean) {
        val myGen = generation.incrementAndGet()
        isActive.set(true)
        closeActiveConnectionAsync()
        activeThread.getAndSet(null)?.interrupt()

        postState(myGen, CameraStreamState.CONNECTING, null)

        val worker = Thread({
            streamLoop(myGen, enhance, zoom2x)
        }, "z1-cam-stream-$myGen").apply {
            isDaemon = true
        }
        activeThread.set(worker)
        worker.start()
    }

    fun stop(emitOffState: Boolean = true) {
        isActive.set(false)
        generation.incrementAndGet()
        pendingBitmap.set(null)
        uiHandler.removeCallbacks(deliverFrameRunnable)
        closeActiveConnectionAsync()
        activeThread.getAndSet(null)?.interrupt()
        if (emitOffState) {
            uiHandler.post {
                if (!isActive.get()) {
                    onStateChanged(CameraStreamState.OFF, null)
                }
            }
        }
    }

    fun shutdown() {
        stop(emitOffState = false)
        disconnectExecutor.shutdownNow()
    }

    private fun closeActiveConnectionAsync() {
        val conn = activeConn.getAndSet(null) ?: return
        try {
            disconnectExecutor.execute {
                try {
                    conn.disconnect()
                } catch (_: Exception) {
                }
            }
        } catch (_: Exception) {
        }
    }

    private fun isCurrent(myGen: Long): Boolean = generation.get() == myGen

    private fun postState(myGen: Long, state: CameraStreamState, detail: String?) {
        uiHandler.post {
            if (isCurrent(myGen)) {
                onStateChanged(state, detail)
            }
        }
    }

    private fun streamLoop(myGen: Long, enhance: Boolean, zoom2x: Boolean) {
        while (isCurrent(myGen)) {
            postState(myGen, CameraStreamState.CONNECTING, null)
            val (conn, err) = Z1SummaryClient.openCameraStreamConnection(
                context = appContext,
                enhance = enhance,
                zoom2x = zoom2x,
            )
            if (!isCurrent(myGen)) {
                try {
                    conn?.disconnect()
                } catch (_: Exception) {
                }
                return
            }
            if (conn == null) {
                postState(myGen, CameraStreamState.UNAVAILABLE, err ?: "Camera unavailable")
                if (!sleepInterruptibly(RETRY_DELAY_MS, myGen)) return
                continue
            }

            activeConn.set(conn)
            var gotFrame = false
            try {
                conn.inputStream.use { stream ->
                    val reader = MjpegFrameReader(stream)
                    while (isCurrent(myGen)) {
                        val jpegBytes = reader.readNextFrame { !isCurrent(myGen) } ?: break
                        if (!isCurrent(myGen)) break
                        val bmp = BitmapFactory.decodeByteArray(jpegBytes, 0, jpegBytes.size)
                        if (bmp != null) {
                            if (!gotFrame) {
                                gotFrame = true
                                postState(myGen, CameraStreamState.LIVE, null)
                            }
                            pendingBitmap.set(bmp)
                            uiHandler.removeCallbacks(deliverFrameRunnable)
                            uiHandler.post(deliverFrameRunnable)
                        }
                    }
                }
            } catch (exc: Exception) {
                if (isCurrent(myGen)) {
                    postState(
                        myGen,
                        CameraStreamState.UNAVAILABLE,
                        exc.message ?: exc.javaClass.simpleName,
                    )
                }
            } finally {
                activeConn.compareAndSet(conn, null)
                try {
                    conn.disconnect()
                } catch (_: Exception) {
                }
            }

            if (!isCurrent(myGen)) return
            if (!gotFrame) {
                postState(myGen, CameraStreamState.UNAVAILABLE, "No camera frames received")
            } else {
                postState(myGen, CameraStreamState.UNAVAILABLE, "Stream interrupted — retrying")
            }
            if (!sleepInterruptibly(RETRY_DELAY_MS, myGen)) return
        }
    }

    private fun sleepInterruptibly(delayMs: Long, myGen: Long): Boolean {
        val deadline = System.currentTimeMillis() + delayMs
        while (isCurrent(myGen)) {
            val rem = deadline - System.currentTimeMillis()
            if (rem <= 0L) return true
            try {
                Thread.sleep(rem.coerceAtMost(250L))
            } catch (_: InterruptedException) {
                return false
            }
        }
        return false
    }

    companion object {
        private const val RETRY_DELAY_MS = 3500L
    }
}
