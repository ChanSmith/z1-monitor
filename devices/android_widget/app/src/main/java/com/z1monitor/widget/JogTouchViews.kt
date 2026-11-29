package com.z1monitor.widget

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.graphics.RectF
import android.os.Handler
import android.os.Looper
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.View
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * Interactive 3-zone concentric XY joystick for Makera Z1 manual jog control.
 * Dragging UP moves -Y (toward back of machine); DOWN moves +Y (toward front).
 * Streams bounded pulses every 180 ms while held and disallows parent ScrollView interception.
 */
class XyJoystickView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
) : View(context, attrs) {

    var controlsEnabled: Boolean = false
        set(value) {
            if (field != value) {
                field = value
                if (!value) stopDragging(notifyRelease = false)
                invalidate()
            }
        }

    var onJogPulse: ((dx: Double, dy: Double, feed: Int) -> Unit)? = null
    var onRelease: (() -> Unit)? = null
    var onBlockedTap: (() -> Unit)? = null

    private val handler = Handler(Looper.getMainLooper())
    private var dragging = false
    private var puckDx = 0f
    private var puckDy = 0f
    private var activeZone = 0 // 0=idle, 1=slow, 2=med, 3=fast
    private var curDxMm = 0.0
    private var curDyMm = 0.0
    private var curFeed = 0
    private var curLabel = "XY Drag"

    private val pulseRunnable = object : Runnable {
        override fun run() {
            if (!dragging || !controlsEnabled) return
            if (activeZone > 0 && (abs(curDxMm) > 0.001 || abs(curDyMm) > 0.001)) {
                onJogPulse?.invoke(curDxMm, curDyMm, curFeed)
            }
            handler.postDelayed(this, 180L)
        }
    }

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#0F172A")
        style = Paint.Style.FILL
    }
    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#334155")
        style = Paint.Style.STROKE
        strokeWidth = 3f
    }
    private val crossPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#334155")
        style = Paint.Style.STROKE
        strokeWidth = 2f
    }
    private val ringFastPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#80F59E0B")
        style = Paint.Style.STROKE
        strokeWidth = 2.5f
        pathEffect = DashPathEffect(floatArrayOf(10f, 8f), 0f)
    }
    private val ringMedPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#8038BDF8")
        style = Paint.Style.STROKE
        strokeWidth = 2.5f
        pathEffect = DashPathEffect(floatArrayOf(8f, 6f), 0f)
    }
    private val ringSlowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#9010B981")
        style = Paint.Style.STROKE
        strokeWidth = 2.5f
    }
    private val stemPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#94A3B8")
        style = Paint.Style.STROKE
        strokeWidth = 6f
        strokeCap = Paint.Cap.ROUND
    }
    private val puckFillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#CBD5E1")
        style = Paint.Style.FILL
    }
    private val puckStrokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#0B1120")
        style = Paint.Style.STROKE
        strokeWidth = 4f
    }
    private val tagPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        textSize = 24f
        isFakeBoldText = true
    }
    private val zonePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        textSize = 20f
        isFakeBoldText = true
    }
    private val badgeBgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#CC0C0F14")
        style = Paint.Style.FILL
    }
    private val badgeTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#E2E8F0")
        textAlign = Paint.Align.CENTER
        textSize = 22f
        isFakeBoldText = true
    }

    override fun onDetachedFromWindow() {
        super.onDetachedFromWindow()
        stopDragging(notifyRelease = false)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        val cx = w / 2f
        val cy = h / 2f
        val r = (min(w, h) / 2f) - 6f
        if (r <= 10f) return

        val density = resources.displayMetrics.density
        tagPaint.textSize = 10.5f * density
        zonePaint.textSize = 9.5f * density
        badgeTextPaint.textSize = 10f * density

        alpha = if (controlsEnabled) 1f else 0.45f

        canvas.drawCircle(cx, cy, r, bgPaint)
        canvas.drawCircle(cx, cy, r, borderPaint)

        // Concentric 3-zone speed rings
        canvas.drawCircle(cx, cy, r * 0.88f, ringFastPaint)
        canvas.drawCircle(cx, cy, r * 0.62f, ringMedPaint)
        canvas.drawCircle(cx, cy, r * 0.36f, ringSlowPaint)

        // Crosshairs
        canvas.drawLine(cx - r * 0.85f, cy, cx + r * 0.85f, cy, crossPaint)
        canvas.drawLine(cx, cy - r * 0.85f, cx, cy + r * 0.85f, crossPaint)

        // Axis labels (-Y at TOP, +Y at BOTTOM, -X LEFT, +X RIGHT)
        tagPaint.color = Color.parseColor("#4ADE80")
        canvas.drawText("-Y", cx, cy - r + 15f * density, tagPaint)
        canvas.drawText("+Y", cx, cy + r - 6f * density, tagPaint)

        tagPaint.color = Color.parseColor("#F87171")
        canvas.drawText("-X", cx - r + 14f * density, cy + 4f * density, tagPaint)
        canvas.drawText("+X", cx + r - 14f * density, cy + 4f * density, tagPaint)

        // Zone markers
        zonePaint.color = Color.parseColor("#34D399")
        canvas.drawText("S", cx + r * 0.25f, cy - r * 0.22f, zonePaint)
        zonePaint.color = Color.parseColor("#38BDF8")
        canvas.drawText("M", cx + r * 0.44f, cy - r * 0.41f, zonePaint)
        zonePaint.color = Color.parseColor("#FBBF24")
        canvas.drawText("F", cx + r * 0.63f, cy - r * 0.60f, zonePaint)

        // Stem + puck
        val px = cx + puckDx
        val py = cy + puckDy
        val activeColor = when (activeZone) {
            1 -> Color.parseColor("#10B981")
            2 -> Color.parseColor("#38BDF8")
            3 -> Color.parseColor("#F59E0B")
            else -> Color.parseColor("#CBD5E1")
        }
        if (dragging && hypot(puckDx.toDouble(), puckDy.toDouble()) > 4.0) {
            stemPaint.color = activeColor
            canvas.drawLine(cx, cy, px, py, stemPaint)
        }
        puckFillPaint.color = activeColor
        val puckR = (17f * density).coerceAtMost(r * 0.24f)
        canvas.drawCircle(px, py, puckR, puckFillPaint)
        canvas.drawCircle(px, py, puckR, puckStrokePaint)

        // Bottom pill readout
        val pillW = badgeTextPaint.measureText(curLabel) + 18f * density
        val pillH = 18f * density
        val pillTop = cy + r * 0.56f
        val rect = RectF(cx - pillW / 2f, pillTop, cx + pillW / 2f, pillTop + pillH)
        canvas.drawRoundRect(rect, pillH / 2f, pillH / 2f, badgeBgPaint)
        canvas.drawText(curLabel, cx, pillTop + pillH * 0.72f, badgeTextPaint)
    }

    private fun updateFromTouch(x: Float, y: Float) {
        val cx = width / 2f
        val cy = height / 2f
        val maxR = ((min(width, height) / 2f) - 10f).coerceAtLeast(24f)
        var dx = x - cx
        var dy = y - cy
        var dist = hypot(dx.toDouble(), dy.toDouble()).toFloat()
        if (dist > maxR) {
            val s = maxR / dist
            dx *= s
            dy *= s
            dist = maxR
        }
        puckDx = dx
        puckDy = dy

        val norm = dist / maxR
        if (norm < 0.16f) {
            activeZone = 0
            curDxMm = 0.0
            curDyMm = 0.0
            curFeed = 0
            curLabel = "XY Drag"
            invalidate()
            return
        }

        var nx = (dx / dist).toDouble()
        var ny = (dy / dist).toDouble() // Screen down = +Y (front), up = -Y (back)
        val sinSnap = sin(Math.toRadians(18.0))
        if (abs(nx) < sinSnap) {
            nx = 0.0
            ny = if (ny >= 0.0) 1.0 else -1.0
        } else if (abs(ny) < sinSnap) {
            ny = 0.0
            nx = if (nx >= 0.0) 1.0 else -1.0
        }

        val step: Double
        val zLabel: String
        when {
            norm >= 0.70f -> {
                activeZone = 3
                zLabel = "FAST"
                step = 4.0
                curFeed = 1500
            }
            norm >= 0.40f -> {
                activeZone = 2
                zLabel = "MED"
                step = 1.5
                curFeed = 600
            }
            else -> {
                activeZone = 1
                zLabel = "SLOW"
                step = 0.25
                curFeed = 150
            }
        }

        curDxMm = ((nx * step) * 1000.0).roundToInt() / 1000.0
        curDyMm = ((ny * step) * 1000.0).roundToInt() / 1000.0

        val dirs = buildString {
            if (curDxMm > 0.01) append("+X") else if (curDxMm < -0.01) append("-X")
            if (curDyMm > 0.01) {
                if (isNotEmpty()) append(" ")
                append("+Y")
            } else if (curDyMm < -0.01) {
                if (isNotEmpty()) append(" ")
                append("-Y")
            }
        }
        curLabel = "$zLabel · $dirs"
        invalidate()
    }

    private fun stopDragging(notifyRelease: Boolean) {
        val wasDragging = dragging
        dragging = false
        handler.removeCallbacks(pulseRunnable)
        puckDx = 0f
        puckDy = 0f
        activeZone = 0
        curDxMm = 0.0
        curDyMm = 0.0
        curFeed = 0
        curLabel = "XY Drag"
        parent?.requestDisallowInterceptTouchEvent(false)
        invalidate()
        if (notifyRelease && wasDragging) {
            onRelease?.invoke()
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (!controlsEnabled) {
            if (event.actionMasked == MotionEvent.ACTION_UP) {
                onBlockedTap?.invoke()
            }
            return true
        }
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                parent?.requestDisallowInterceptTouchEvent(true)
                dragging = true
                updateFromTouch(event.x, event.y)
                handler.removeCallbacks(pulseRunnable)
                if (activeZone > 0) {
                    onJogPulse?.invoke(curDxMm, curDyMm, curFeed)
                }
                handler.postDelayed(pulseRunnable, 180L)
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                if (dragging) {
                    parent?.requestDisallowInterceptTouchEvent(true)
                    updateFromTouch(event.x, event.y)
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                stopDragging(notifyRelease = true)
                return true
            }
        }
        return super.onTouchEvent(event)
    }
}

/**
 * Interactive 3-zone vertical Z-axis speed lever.
 * Dragging UP sends +Z; dragging DOWN sends -Z.
 */
class ZLeverView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
) : View(context, attrs) {

    var controlsEnabled: Boolean = false
        set(value) {
            if (field != value) {
                field = value
                if (!value) stopDragging(notifyRelease = false)
                invalidate()
            }
        }

    var onJogPulse: ((dz: Double, feed: Int) -> Unit)? = null
    var onRelease: (() -> Unit)? = null
    var onBlockedTap: (() -> Unit)? = null

    private val handler = Handler(Looper.getMainLooper())
    private var dragging = false
    private var handleDy = 0f
    private var activeZone = 0 // 0=idle, 1=slow, 2=med, 3=fast
    private var curDzMm = 0.0
    private var curFeed = 0
    private var curLabel = "Z"

    private val pulseRunnable = object : Runnable {
        override fun run() {
            if (!dragging || !controlsEnabled) return
            if (activeZone > 0 && abs(curDzMm) > 0.001) {
                onJogPulse?.invoke(curDzMm, curFeed)
            }
            handler.postDelayed(this, 180L)
        }
    }

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#0F172A")
        style = Paint.Style.FILL
    }
    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#8060A5FA")
        style = Paint.Style.STROKE
        strokeWidth = 3f
    }
    private val bandPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
    }
    private val centerLinePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#64748B")
        strokeWidth = 2.5f
    }
    private val handlePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
    }
    private val handleTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        isFakeBoldText = true
    }
    private val zoneTextPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.RIGHT
        isFakeBoldText = true
    }

    override fun onDetachedFromWindow() {
        super.onDetachedFromWindow()
        stopDragging(notifyRelease = false)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 10f || h <= 20f) return
        val density = resources.displayMetrics.density
        val radius = 12f * density
        alpha = if (controlsEnabled) 1f else 0.45f

        val outer = RectF(3f, 3f, w - 3f, h - 3f)
        canvas.drawRoundRect(outer, radius, radius, bgPaint)

        // 6 speed bands (F/M/S top and S/M/F bottom)
        val bandH = (h - 6f) / 6f
        val bandColors = intArrayOf(
            Color.parseColor("#26F59E0B"),
            Color.parseColor("#2238BDF8"),
            Color.parseColor("#2210B981"),
            Color.parseColor("#2210B981"),
            Color.parseColor("#2238BDF8"),
            Color.parseColor("#26F59E0B"),
        )
        val bandLabels = arrayOf("F", "M", "S", "S", "M", "F")
        val labelColors = intArrayOf(
            Color.parseColor("#FBBF24"),
            Color.parseColor("#38BDF8"),
            Color.parseColor("#34D399"),
            Color.parseColor("#34D399"),
            Color.parseColor("#38BDF8"),
            Color.parseColor("#FBBF24"),
        )
        zoneTextPaint.textSize = 9.5f * density
        for (i in 0 until 6) {
            bandPaint.color = bandColors[i]
            val top = 3f + i * bandH
            canvas.drawRect(5f, top, w - 5f, top + bandH, bandPaint)
            zoneTextPaint.color = labelColors[i]
            canvas.drawText(bandLabels[i], w - 7f * density, top + bandH * 0.65f, zoneTextPaint)
        }

        // Center deadzone line + border
        canvas.drawLine(6f, h / 2f, w - 6f, h / 2f, centerLinePaint)
        canvas.drawRoundRect(outer, radius, radius, borderPaint)

        // Draggable handle
        val handleH = 28f * density
        val handleW = (w - 14f * density).coerceAtLeast(24f)
        val cy = (h / 2f) + handleDy
        val hRect = RectF(
            (w - handleW) / 2f,
            cy - handleH / 2f,
            (w + handleW) / 2f,
            cy + handleH / 2f,
        )
        handlePaint.color = when (activeZone) {
            1 -> Color.parseColor("#10B981")
            2 -> Color.parseColor("#38BDF8")
            3 -> Color.parseColor("#F59E0B")
            else -> Color.parseColor("#CBD5E1")
        }
        canvas.drawRoundRect(hRect, 8f * density, 8f * density, handlePaint)
        handleTextPaint.color = Color.parseColor("#0B1120")
        handleTextPaint.textSize = 12f * density
        canvas.drawText(curLabel, w / 2f, cy + 4.5f * density, handleTextPaint)
    }

    private fun updateFromTouch(y: Float) {
        val cy = height / 2f
        val maxD = (height * 0.42f).coerceAtLeast(24f)
        val dy = (y - cy).coerceIn(-maxD, maxD)
        handleDy = dy
        val norm = abs(dy) / maxD
        if (norm < 0.16f) {
            activeZone = 0
            curDzMm = 0.0
            curFeed = 0
            curLabel = "Z"
            invalidate()
            return
        }
        val dir = if (dy < 0f) 1.0 else -1.0 // UP = +Z, DOWN = -Z
        val step: Double
        when {
            norm >= 0.70f -> {
                activeZone = 3
                step = 2.5
                curFeed = 800
            }
            norm >= 0.40f -> {
                activeZone = 2
                step = 0.75
                curFeed = 350
            }
            else -> {
                activeZone = 1
                step = 0.15
                curFeed = 100
            }
        }
        curDzMm = ((dir * step) * 1000.0).roundToInt() / 1000.0
        curLabel = if (dir > 0.0) "+Z" else "-Z"
        invalidate()
    }

    private fun stopDragging(notifyRelease: Boolean) {
        val wasDragging = dragging
        dragging = false
        handler.removeCallbacks(pulseRunnable)
        handleDy = 0f
        activeZone = 0
        curDzMm = 0.0
        curFeed = 0
        curLabel = "Z"
        parent?.requestDisallowInterceptTouchEvent(false)
        invalidate()
        if (notifyRelease && wasDragging) {
            onRelease?.invoke()
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (!controlsEnabled) {
            if (event.actionMasked == MotionEvent.ACTION_UP) {
                onBlockedTap?.invoke()
            }
            return true
        }
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                parent?.requestDisallowInterceptTouchEvent(true)
                dragging = true
                updateFromTouch(event.y)
                handler.removeCallbacks(pulseRunnable)
                if (activeZone > 0) {
                    onJogPulse?.invoke(curDzMm, curFeed)
                }
                handler.postDelayed(pulseRunnable, 180L)
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                if (dragging) {
                    parent?.requestDisallowInterceptTouchEvent(true)
                    updateFromTouch(event.y)
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                stopDragging(notifyRelease = true)
                return true
            }
        }
        return super.onTouchEvent(event)
    }
}
