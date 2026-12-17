package com.z1monitor.widget

import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.view.View
import android.widget.RemoteViews
import androidx.core.app.ActivityCompat
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

data class Z1NotificationModel(
    val title: String,
    val contentText: String,
    val bigText: String,
    val subText: String?,
    val progressPct: Int?, // null = hide progress bar, 0..100 = determinate bar
    val accentColor: Int,
    val isToolSwapWaiting: Boolean,
    val toolSwapAlertText: String?,
    val isCountingDown: Boolean,
    val headerChronoTargetMs: Long?,
    val swapRowVisible: Boolean,
    val swapLabelShort: String,
    val swapLabelLong: String,
    val swapRemSec: Int?,
    val swapStaticText: String?,
    val finishLabelShort: String,
    val finishLabelLong: String,
    val finishRemSec: Int?,
    val finishStaticText: String?,
    val jobDetailText: String,
    val promoteToActive: Boolean,
    val promoteInSec: Int?,
)

/**
 * Pure Kotlin formatter for the persistent Android status notification.
 * Computes both live SystemUI Chronometer countdown targets (for Next Tool Change
 * and Job Finish Time) and automatic Silent -> Prominent promotion based on the
 * user's configurable countdown threshold.
 */
object Z1NotificationFormatter {
    const val COLOR_AMBER = 0xFFF59E0B.toInt()
    const val COLOR_GREEN = 0xFF10B981.toInt()
    const val COLOR_RED = 0xFFEF4444.toInt()
    const val COLOR_CYAN = 0xFF38BDF8.toInt()
    const val COLOR_MUTED = 0xFF64748B.toInt()

    fun buildToolSwapKey(snap: Z1SummarySnapshot): String {
        val jobKey = snap.job.trim().lowercase(Locale.US)
        val nameKey = snap.tcName.trim().lowercase(Locale.US)
        return "$jobKey|T${snap.tcTool}|$nameKey|${snap.pct.coerceIn(0, 100)}"
    }

    fun shouldTriggerToolSwapAlarm(
        prevWaiting: Boolean,
        nowWaiting: Boolean,
        alarmEnabled: Boolean,
        prevSwapKey: String = "",
        nowSwapKey: String = "",
    ): Boolean {
        if (!alarmEnabled || !nowWaiting) return false
        if (!prevWaiting) return true
        // Even if a poll missed the brief Idle/Run gap between cancelling a job at tool change #1
        // and hitting tool change #2 of a modified job, a distinct tool-swap signature still fires!
        return prevSwapKey.isNotEmpty() && nowSwapKey.isNotEmpty() && nowSwapKey != prevSwapKey
    }

    fun buildScheduledPauseKey(snap: Z1SummarySnapshot): String {
        val jobKey = snap.job.trim().ifBlank { "job" }
        val opKey = snap.spOp.trim().ifBlank { "op" }
        return "sp|$jobKey|${snap.spSeg}|$opKey"
    }

    fun shouldTriggerScheduledPauseAlarm(
        prevWaiting: Boolean,
        nowWaiting: Boolean,
        alarmEnabled: Boolean,
        prevKey: String = "",
        nowKey: String = "",
    ): Boolean {
        if (!alarmEnabled || !nowWaiting) return false
        if (!prevWaiting) return true
        return prevKey.isNotEmpty() && nowKey.isNotEmpty() && nowKey != prevKey
    }

    fun computeServicePollDelayMs(
        networkConnected: Boolean,
        onWifi: Boolean,
        snap: Z1SummarySnapshot?,
        lastActiveSeenMs: Long,
        nowMs: Long = System.currentTimeMillis(),
    ): Long {
        if (!networkConnected) {
            return 120_000L
        }
        val isLocal = onWifi && (snap == null || !snap.viaRemote)
        if (snap != null && snap.xferActive) {
            return if (isLocal) 3_000L else 6_000L
        }
        val reachable = snap != null && snap.reachable
        val connected = reachable && snap!!.connected
        val stLow = if (connected) snap!!.state.lowercase(Locale.US) else ""
        val isToolWait = connected && (snap!!.tcWait || stLow == "tool")
        val isSpWait = connected && !isToolWait && snap!!.spWait
        if (isToolWait || isSpWait) {
            return when {
                isLocal -> 10_000L
                onWifi -> 20_000L
                else -> 30_000L
            }
        }
        val activeCut = connected && stLow in setOf("run", "hold", "pause", "wait", "door")
        if (activeCut) {
            val ageSec = if (stLow == "run" && snap!!.fetchedAtMs > 0L) {
                ((nowMs - snap.fetchedAtMs).coerceAtLeast(0L) / 1000L).toInt()
            } else {
                0
            }
            val liveSpEta = if (snap!!.spHas && snap.spEtaSec > 0) (snap.spEtaSec - ageSec).coerceAtLeast(0) else Int.MAX_VALUE
            val liveTcEta = if (snap.tcHas && snap.tcEtaSec > 0) (snap.tcEtaSec - ageSec).coerceAtLeast(0) else Int.MAX_VALUE
            val liveRem = if (snap.remSec > 0) (snap.remSec - ageSec).coerceAtLeast(0) else Int.MAX_VALUE
            val nextEventSec = minOf(liveSpEta, liveTcEta, liveRem)
            val approaching = nextEventSec <= 120
            return when {
                isLocal && approaching -> 10_000L
                isLocal -> 20_000L
                onWifi && approaching -> 20_000L
                onWifi -> 45_000L
                approaching -> 45_000L
                else -> 90_000L
            }
        }
        // Fast recovery during brief server restarts (first 5 minutes after an active cut)
        val recentlyActive = lastActiveSeenMs > 0L && (nowMs - lastActiveSeenMs) in 0L until 300_000L
        if (!reachable && recentlyActive) {
            return if (onWifi) 15_000L else 30_000L
        }
        return when {
            onWifi -> 180_000L
            else -> 600_000L
        }
    }

    fun shouldTriggerJobFinishAlarm(
        prevWasRunning: Boolean,
        prevPct: Int,
        prevRemSec: Int,
        nowConnected: Boolean,
        nowState: String,
        nowToolWait: Boolean,
        finishAlarmEnabled: Boolean,
    ): Boolean {
        if (!finishAlarmEnabled || !prevWasRunning || !nowConnected || nowToolWait) return false
        val stLow = nowState.trim().lowercase(Locale.US)
        if (stLow != "idle") return false
        return prevPct >= 85 || prevRemSec in 1..120
    }

    fun computePromotion(
        isActiveJob: Boolean,
        isCountingDown: Boolean,
        isToolWait: Boolean,
        nextEventSec: Int?,
        promoteMinutes: Int,
    ): Pair<Boolean, Int?> {
        if (isToolWait) return Pair(promoteMinutes != 0, null)
        if (!isActiveJob) return Pair(false, null)
        if (promoteMinutes == 0) return Pair(false, null)
        if (promoteMinutes < 0) return Pair(true, null)
        val thresholdSec = promoteMinutes * 60
        if (nextEventSec == null || nextEventSec <= 0) return Pair(false, null)
        if (nextEventSec <= thresholdSec) return Pair(true, null)
        val untilPromote = if (isCountingDown) (nextEventSec - thresholdSec).coerceAtLeast(1) else null
        return Pair(false, untilPromote)
    }

    fun buildModel(
        snap: Z1SummarySnapshot?,
        cachedSnap: Z1SummarySnapshot?,
        use24h: Boolean,
        durFmt: String,
        nowMs: Long = System.currentTimeMillis(),
        promoteMinutes: Int = 10,
        toolAlarmEnabled: Boolean = true,
        finishAlarmEnabled: Boolean = false,
    ): Z1NotificationModel {
        if (snap == null || !snap.reachable) {
            return buildOfflineModel(snap, cachedSnap, use24h, durFmt, nowMs)
        }

        val stLow = snap.state.lowercase(Locale.US)
        val isToolWait = snap.tcWait || stLow == "tool"
        val isRunning = snap.connected && stLow == "run" && !isToolWait
        val isPaused = snap.connected && !isToolWait && stLow in setOf("hold", "pause", "door", "wait")
        val ageSec = if (isRunning && snap.fetchedAtMs > 0L) {
            ((nowMs - snap.fetchedAtMs).coerceAtLeast(0L) / 1000L).toInt()
        } else {
            0
        }
        val liveRemSec = (snap.remSec - ageSec).coerceAtLeast(0)
        val liveTcEtaSec = if (snap.tcHas) (snap.tcEtaSec - ageSec).coerceAtLeast(0) else 0
        val liveSpEtaSec = if (snap.spHas) (snap.spEtaSec - ageSec).coerceAtLeast(0) else 0
        val jobName = snap.job.ifBlank { "Makera Z1 CNC" }
        val pct = snap.pct.coerceIn(0, 100)

        // Active SD file upload/download when CNC is not actively cutting or waiting on tool swap
        if (snap.xferActive && !isRunning && !isToolWait) {
            val isUpload = snap.xferDir == "upload"
            val xPct = snap.xferPct.coerceIn(0, 100)
            val stageLow = snap.xferStage.lowercase(Locale.US)
            val fileLabel = snap.xferFile.ifBlank { jobName }
            val actionVerb = when {
                stageLow == "checking_md5" -> "Checking MD5"
                stageLow == "starting" -> "Starting job"
                isUpload || stageLow == "uploading" -> "Uploading $xPct%"
                else -> "Downloading $xPct%"
            }
            val bytesStr = Z1SummaryClient.formatTransferBytes(snap.xferBytesDone, snap.xferBytesTotal)
            val collapsed = if (bytesStr.isNotBlank()) "$actionVerb · $bytesStr" else actionVerb
            return Z1NotificationModel(
                title = "${if (isUpload) "SD Upload" else "SD Sync"} · $xPct% · $fileLabel",
                contentText = collapsed,
                bigText = "$actionVerb — $fileLabel\n${bytesStr.ifBlank { "SD Transfer" }}",
                subText = "$xPct%",
                progressPct = xPct,
                accentColor = if (isUpload) COLOR_AMBER else COLOR_CYAN,
                isToolSwapWaiting = false,
                toolSwapAlertText = null,
                isCountingDown = false,
                headerChronoTargetMs = null,
                swapRowVisible = false,
                swapLabelShort = "",
                swapLabelLong = "",
                swapRemSec = null,
                swapStaticText = null,
                finishLabelShort = "${if (isUpload) "Uploading" else "Downloading"} $fileLabel",
                finishLabelLong = "$actionVerb · $fileLabel",
                finishRemSec = null,
                finishStaticText = "$xPct%",
                jobDetailText = bytesStr.ifBlank { "CNC State: ${snap.state}" },
                promoteToActive = false,
                promoteInSec = null,
            )
        }

        if (!snap.connected) {
            return Z1NotificationModel(
                title = "Makera Z1 · Disconnected",
                contentText = "CNC offline — waiting for connection",
                bigText = "CNC is currently disconnected.\nTap to open Z1 Monitor.",
                subText = if (snap.viaRemote) "Remote" else "LAN",
                progressPct = null,
                accentColor = COLOR_MUTED,
                isToolSwapWaiting = false,
                toolSwapAlertText = null,
                isCountingDown = false,
                headerChronoTargetMs = null,
                swapRowVisible = false,
                swapLabelShort = "",
                swapLabelLong = "",
                swapRemSec = null,
                swapStaticText = null,
                finishLabelShort = "CNC disconnected",
                finishLabelLong = "CNC disconnected — waiting for machine",
                finishRemSec = null,
                finishStaticText = null,
                jobDetailText = "Tap to open Z1 Monitor",
                promoteToActive = false,
                promoteInSec = null,
            )
        }

        val doneWall = if (liveRemSec > 0) {
            Z1SummaryClient.formatWallClockAt(nowMs + liveRemSec * 1000L, use24h)
        } else {
            ""
        }
        val remDur = if (liveRemSec > 0) Z1SummaryClient.formatDuration(liveRemSec, durFmt) else ""
        val remCompact = if (liveRemSec > 0) {
            Z1SummaryClient.formatDuration(liveRemSec, Z1Prefs.FMT_HM_COMPACT)
        } else {
            ""
        }

        // Tool swap waiting right now!
        if (isToolWait) {
            val tLbl = if (snap.tcTool > 0) "T${snap.tcTool}" else "Tool"
            val tName = snap.tcName.ifBlank { "Manual Tool Change" }
            val title = if (liveRemSec > 0) {
                "INSERT $tLbl NOW · Done $doneWall ($remCompact)"
            } else {
                "INSERT $tLbl NOW · $tName"
            }
            val (promote, _) = computePromotion(
                isActiveJob = true,
                isCountingDown = false,
                isToolWait = true,
                nextEventSec = 0,
                promoteMinutes = promoteMinutes,
            )
            return Z1NotificationModel(
                title = title,
                contentText = "$tName · $jobName ($pct%)",
                bigText = "Next Tool Change: INSERT $tLbl NOW — $tName\nFinish Time: $doneWall ($remDur left · $pct%)",
                subText = "TOOL SWAP · $pct%",
                progressPct = pct,
                accentColor = COLOR_RED,
                isToolSwapWaiting = true,
                toolSwapAlertText = "Insert $tLbl ($tName) on Makera Z1 to continue $jobName.",
                isCountingDown = false,
                headerChronoTargetMs = null,
                swapRowVisible = true,
                swapLabelShort = "INSERT $tLbl · $tName",
                swapLabelLong = "INSERT $tLbl NOW ($tName)",
                swapRemSec = null,
                swapStaticText = "NOW",
                finishLabelShort = if (liveRemSec > 0) "Finish @ $doneWall" else "Job paused at $pct%",
                finishLabelLong = if (liveRemSec > 0) "Finish @ $doneWall · $pct%" else "Job paused · $pct%",
                finishRemSec = if (liveRemSec > 0) liveRemSec else null,
                finishStaticText = if (liveRemSec > 0) remDur else "$pct%",
                jobDetailText = buildString {
                    append(jobName)
                    if (snap.op.isNotBlank()) append(" · ${snap.op}")
                },
                promoteToActive = promote,
                promoteInSec = null,
            )
        }

        // Scheduled Pause after operation triggered right now!
        if (snap.spWait) {
            val doneOp = snap.spOp.ifBlank { snap.op.ifBlank { "Operation" } }
            val title = if (liveRemSec > 0) {
                "⏸ PAUSED AFTER OP · Done $doneWall ($remCompact)"
            } else {
                "⏸ PAUSED AFTER $doneOp"
            }
            val (promote, _) = computePromotion(
                isActiveJob = true,
                isCountingDown = false,
                isToolWait = true,
                nextEventSec = 0,
                promoteMinutes = promoteMinutes,
            )
            return Z1NotificationModel(
                title = title,
                contentText = "Completed $doneOp · $jobName ($pct%)",
                bigText = "Scheduled Pause Triggered: Completed $doneOp\nSpindle stopped & Z retracted. Inspect workpiece, then Resume or Abort.\nFinish Time: $doneWall ($remDur left · $pct%)",
                subText = "AUTO PAUSE · $pct%",
                progressPct = pct,
                accentColor = COLOR_AMBER,
                isToolSwapWaiting = false,
                toolSwapAlertText = "Completed $doneOp on Makera Z1. Spindle stopped & Z retracted — inspect to Resume or Abort.",
                isCountingDown = false,
                headerChronoTargetMs = null,
                swapRowVisible = true,
                swapLabelShort = "⏸ PAUSED AFTER $doneOp",
                swapLabelLong = "⏸ PAUSED AFTER $doneOp — Resume or Abort",
                swapRemSec = null,
                swapStaticText = "PAUSED",
                finishLabelShort = if (liveRemSec > 0) "Finish @ $doneWall" else "Job paused at $pct%",
                finishLabelLong = if (liveRemSec > 0) "Finish @ $doneWall · $pct%" else "Job paused · $pct%",
                finishRemSec = if (liveRemSec > 0) liveRemSec else null,
                finishStaticText = if (liveRemSec > 0) remDur else "$pct%",
                jobDetailText = buildString {
                    append(jobName)
                    if (snap.op.isNotBlank()) append(" · ${snap.op}")
                },
                promoteToActive = promote,
                promoteInSec = null,
            )
        }

        val stateLabel = when {
            isRunning -> "Running"
            isPaused -> if (stLow == "hold") "Hold" else "Paused"
            else -> snap.state.ifBlank { "Idle" }
        }
        val hasActiveJob = isRunning || isPaused || liveRemSec > 0 || pct > 0

        if (!hasActiveJob) {
            return Z1NotificationModel(
                title = "Makera Z1 · $stateLabel",
                contentText = "Ready — no active cut",
                bigText = "State: $stateLabel\nReady for next job.",
                subText = if (snap.viaRemote) "Remote" else "LAN",
                progressPct = null,
                accentColor = COLOR_MUTED,
                isToolSwapWaiting = false,
                toolSwapAlertText = null,
                isCountingDown = false,
                headerChronoTargetMs = null,
                swapRowVisible = false,
                swapLabelShort = "",
                swapLabelLong = "",
                swapRemSec = null,
                swapStaticText = null,
                finishLabelShort = "Makera Z1 · $stateLabel",
                finishLabelLong = "Ready — no active cut",
                finishRemSec = null,
                finishStaticText = null,
                jobDetailText = if (snap.activeTool > 0) "Loaded Tool: T${snap.activeTool}" else "Idle",
                promoteToActive = false,
                promoteInSec = null,
            )
        }

        val accent = if (isRunning) COLOR_GREEN else COLOR_AMBER
        val pausePrefix = if (isPaused) "⏸ " else ""
        val swapBell = if (toolAlarmEnabled) "🔔" else "🔕"
        val finishBell = if (finishAlarmEnabled) "🔔" else "🔕"
        val spSooner = snap.spHas && liveSpEtaSec > 0 && (!snap.tcHas || liveTcEtaSec <= 0 || liveSpEtaSec <= liveTcEtaSec)
        val nextEventSec = when {
            spSooner -> liveSpEtaSec
            snap.tcHas && liveTcEtaSec > 0 -> liveTcEtaSec
            liveRemSec > 0 -> liveRemSec
            else -> null
        }
        val (promote, promoteInSec) = computePromotion(
            isActiveJob = true,
            isCountingDown = isRunning,
            isToolWait = false,
            nextEventSec = nextEventSec,
            promoteMinutes = promoteMinutes,
        )
        val headerTargetMs = if (isRunning && nextEventSec != null && nextEventSec > 0) {
            nowMs + nextEventSec * 1000L
        } else {
            null
        }
        val detailLine = buildString {
            append(jobName)
            if (snap.op.isNotBlank()) append(" · ${snap.op}")
            append(" · F${snap.feedOv}% S${snap.spindleOv}%")
        }

        val subPieces = buildList {
            add("$stateLabel $pct%")
            if (snap.viaRemote) add("Remote")
        }

        if (spSooner) {
            val spWall = Z1SummaryClient.formatWallClockAt(nowMs + liveSpEtaSec * 1000L, use24h)
            val spDur = Z1SummaryClient.formatDuration(liveSpEtaSec, durFmt)
            val spCompact = Z1SummaryClient.formatDuration(liveSpEtaSec, Z1Prefs.FMT_HM_COMPACT)
            val spName = snap.spOp.ifBlank { snap.op.ifBlank { "Op" } }
            val title = if (liveRemSec > 0) {
                "${pausePrefix}⏸$swapBell Pause $spWall ($spCompact) · $finishBell Done $doneWall ($remCompact)"
            } else {
                "${pausePrefix}⏸$swapBell Pause @ $spWall ($spCompact)"
            }
            val spLong = "${pausePrefix}⏸$swapBell Pause after $spName @ $spWall"
            return Z1NotificationModel(
                title = title,
                contentText = "$stateLabel $pct% · $jobName · Auto-pause after $spName",
                bigText = "$spLong ($spDur left)\n$finishBell Finish Time: $doneWall ($remDur left · $pct%)\n$detailLine",
                subText = subPieces.joinToString(" · "),
                progressPct = pct,
                accentColor = accent,
                isToolSwapWaiting = false,
                toolSwapAlertText = null,
                isCountingDown = isRunning,
                headerChronoTargetMs = headerTargetMs,
                swapRowVisible = true,
                swapLabelShort = "${pausePrefix}⏸$swapBell Pause @ $spWall",
                swapLabelLong = spLong,
                swapRemSec = liveSpEtaSec,
                swapStaticText = if (!isRunning) spDur else null,
                finishLabelShort = if (liveRemSec > 0) "$finishBell Finish @ $doneWall" else "$stateLabel · $pct%",
                finishLabelLong = if (liveRemSec > 0) "$finishBell Finish @ $doneWall · $pct%" else "$stateLabel · $pct%",
                finishRemSec = if (liveRemSec > 0) liveRemSec else null,
                finishStaticText = if (!isRunning && liveRemSec > 0) remDur else null,
                jobDetailText = detailLine,
                promoteToActive = promote,
                promoteInSec = promoteInSec,
            )
        }

        if (snap.tcHas) {
            val swapWall = Z1SummaryClient.formatWallClockAt(nowMs + liveTcEtaSec * 1000L, use24h)
            val swapDur = Z1SummaryClient.formatDuration(liveTcEtaSec, durFmt)
            val swapCompact = Z1SummaryClient.formatDuration(liveTcEtaSec, Z1Prefs.FMT_HM_COMPACT)
            val tLbl = if (snap.tcTool > 0) "T${snap.tcTool}" else "Tool"
            val title = if (liveRemSec > 0) {
                "${pausePrefix}$swapBell Swap $swapWall ($swapCompact) · $finishBell Done $doneWall ($remCompact)"
            } else {
                "${pausePrefix}$swapBell Swap $tLbl @ $swapWall ($swapCompact)"
            }
            val swapLong = buildString {
                append("${pausePrefix}$swapBell Swap $tLbl")
                if (snap.tcName.isNotBlank()) append(" (${snap.tcName})")
                append(" @ $swapWall")
            }
            return Z1NotificationModel(
                title = title,
                contentText = "$stateLabel $pct% · $jobName · Next $tLbl",
                bigText = "$swapLong ($swapDur left)\n$finishBell Finish Time: $doneWall ($remDur left · $pct%)\n$detailLine",
                subText = subPieces.joinToString(" · "),
                progressPct = pct,
                accentColor = accent,
                isToolSwapWaiting = false,
                toolSwapAlertText = null,
                isCountingDown = isRunning,
                headerChronoTargetMs = headerTargetMs,
                swapRowVisible = true,
                swapLabelShort = "${pausePrefix}$swapBell Swap $tLbl @ $swapWall",
                swapLabelLong = swapLong,
                swapRemSec = liveTcEtaSec,
                swapStaticText = if (!isRunning) swapDur else null,
                finishLabelShort = if (liveRemSec > 0) "$finishBell Finish @ $doneWall" else "$stateLabel · $pct%",
                finishLabelLong = if (liveRemSec > 0) "$finishBell Finish @ $doneWall · $pct%" else "$stateLabel · $pct%",
                finishRemSec = if (liveRemSec > 0) liveRemSec else null,
                finishStaticText = if (!isRunning && liveRemSec > 0) remDur else null,
                jobDetailText = detailLine,
                promoteToActive = promote,
                promoteInSec = promoteInSec,
            )
        }

        val title = if (liveRemSec > 0) {
            "${pausePrefix}$finishBell Done $doneWall ($remCompact left) · $pct%"
        } else {
            "$stateLabel · $pct% · $jobName"
        }
        return Z1NotificationModel(
            title = title,
            contentText = "$stateLabel · $jobName · Final tool",
            bigText = "Next Tool Change: None remaining (final tool)\n$finishBell Finish Time: $doneWall ($remDur left · $pct%)\n$detailLine",
            subText = subPieces.joinToString(" · "),
            progressPct = pct,
            accentColor = accent,
            isToolSwapWaiting = false,
            toolSwapAlertText = null,
            isCountingDown = isRunning,
            headerChronoTargetMs = headerTargetMs,
            swapRowVisible = false,
            swapLabelShort = "",
            swapLabelLong = "",
            swapRemSec = null,
            swapStaticText = null,
            finishLabelShort = if (liveRemSec > 0) "${pausePrefix}$finishBell Finish @ $doneWall" else "$stateLabel · $pct%",
            finishLabelLong = if (liveRemSec > 0) "${pausePrefix}$finishBell Finish @ $doneWall · Final tool ($pct%)" else "$stateLabel · $pct%",
            finishRemSec = if (liveRemSec > 0) liveRemSec else null,
            finishStaticText = if (!isRunning && liveRemSec > 0) remDur else null,
            jobDetailText = detailLine,
            promoteToActive = promote,
            promoteInSec = promoteInSec,
        )
    }

    private fun buildOfflineModel(
        snap: Z1SummarySnapshot?,
        cachedSnap: Z1SummarySnapshot?,
        use24h: Boolean,
        durFmt: String,
        nowMs: Long,
    ): Z1NotificationModel {
        if (cachedSnap != null && cachedSnap.fetchedAtMs > 0L) {
            val ageSec = ((nowMs - cachedSnap.fetchedAtMs).coerceAtLeast(0L) / 1000L).toInt()
            val ageStr = Z1SummaryClient.formatCompactAge(ageSec)
            val estRem = (cachedSnap.remSec - ageSec).coerceAtLeast(0)
            val estSwap = if (cachedSnap.tcHas) (cachedSnap.tcEtaSec - ageSec).coerceAtLeast(0) else 0
            val jobName = cachedSnap.job.ifBlank { "Makera Z1" }

            val collapsed = when {
                cachedSnap.connected && cachedSnap.tcHas && estSwap > 0 -> {
                    val swapWall = Z1SummaryClient.formatWallClockAt(cachedSnap.fetchedAtMs + cachedSnap.tcEtaSec * 1000L, use24h)
                    val swapDur = Z1SummaryClient.formatDuration(estSwap, Z1Prefs.FMT_HM_COMPACT)
                    val doneWall = Z1SummaryClient.formatWallClockAt(cachedSnap.fetchedAtMs + cachedSnap.remSec * 1000L, use24h)
                    "~Swap $swapWall ($swapDur) · ~Done $doneWall"
                }
                cachedSnap.connected && cachedSnap.remSec > 0 && estRem > 0 -> {
                    val doneWall = Z1SummaryClient.formatWallClockAt(cachedSnap.fetchedAtMs + cachedSnap.remSec * 1000L, use24h)
                    val remDur = Z1SummaryClient.formatDuration(estRem, durFmt)
                    "~Done $doneWall ($remDur) · Cached $ageStr ago"
                }
                else -> "Server unreachable · Last seen $ageStr ago"
            }

            return Z1NotificationModel(
                title = collapsed,
                contentText = "Offline · $jobName",
                bigText = "$collapsed\n${snap?.error ?: "Waiting for Z1 Monitor server"}",
                subText = "Cached $ageStr ago",
                progressPct = null,
                accentColor = COLOR_MUTED,
                isToolSwapWaiting = false,
                toolSwapAlertText = null,
                isCountingDown = false,
                headerChronoTargetMs = null,
                swapRowVisible = false,
                swapLabelShort = "",
                swapLabelLong = "",
                swapRemSec = null,
                swapStaticText = null,
                finishLabelShort = collapsed,
                finishLabelLong = collapsed,
                finishRemSec = null,
                finishStaticText = null,
                jobDetailText = "Offline · Cached $ageStr ago · $jobName",
                promoteToActive = false,
                promoteInSec = null,
            )
        }

        return Z1NotificationModel(
            title = "Z1 Monitor · Offline",
            contentText = snap?.error ?: "Server unreachable",
            bigText = "Unable to reach Z1 Monitor server.\nTap to check connection settings.",
            subText = "Offline",
            progressPct = null,
            accentColor = COLOR_MUTED,
            isToolSwapWaiting = false,
            toolSwapAlertText = null,
            isCountingDown = false,
            headerChronoTargetMs = null,
            swapRowVisible = false,
            swapLabelShort = "",
            swapLabelLong = "",
            swapRemSec = null,
            swapStaticText = null,
            finishLabelShort = "Z1 Monitor · Offline",
            finishLabelLong = snap?.error ?: "Server unreachable",
            finishRemSec = null,
            finishStaticText = null,
            jobDetailText = "Tap to check connection settings",
            promoteToActive = false,
            promoteInSec = null,
        )
    }
}

class Z1MonitorNotificationService : Service() {
    private enum class AlarmKind { NONE, TOOL_SWAP, SCHEDULED_PAUSE, JOB_FINISH }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val pollExecutor = Executors.newSingleThreadExecutor()
    private val fetchInFlight = AtomicBoolean(false)

    @Volatile
    private var latestSnap: Z1SummarySnapshot? = null
    @Volatile
    private var lastFetchCompletedAtMs: Long = 0L
    @Volatile
    private var lastToolSwapWaiting: Boolean = false
    @Volatile
    private var lastToolSwapKey: String = ""
    @Volatile
    private var lastScheduledPauseWaiting: Boolean = false
    @Volatile
    private var lastScheduledPauseKey: String = ""
    @Volatile
    private var lastWasRunning: Boolean = false
    @Volatile
    private var lastRunningPct: Int = 0
    @Volatile
    private var lastRunningRemSec: Int = 0
    @Volatile
    private var lastRunningJobName: String = ""
    @Volatile
    private var activeAlarmKind: AlarmKind = AlarmKind.NONE
    @Volatile
    private var activeAlarmTitle: String = ""
    @Volatile
    private var activeAlarmBody: String = ""
    @Volatile
    private var activeAlarmColor: Int = Z1NotificationFormatter.COLOR_RED
    @Volatile
    private var alarmNeedsSoundBurst: Boolean = false
    @Volatile
    private var lastPostedChannelId: String? = null
    @Volatile
    private var screenReceiverRegistered: Boolean = false
    private var udpPushListener: Z1UdpPushListener? = null

    private val screenOnReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action == Intent.ACTION_SCREEN_ON) {
                renderFromLatest()
                val snap = latestSnap
                val ageMs = if (snap != null && snap.fetchedAtMs > 0L) {
                    (System.currentTimeMillis() - snap.fetchedAtMs).coerceAtLeast(0L)
                } else {
                    Long.MAX_VALUE
                }
                val isToolWait = snap != null && snap.reachable && snap.connected &&
                    (snap.tcWait || snap.state.equals("Tool", ignoreCase = true))
                if (snap == null || !snap.reachable || isToolWait || ageMs >= 10_000L) {
                    fetchAndUpdateAsync(scheduleNext = true, force = false)
                }
            }
        }
    }

    private val pollRunnable = object : Runnable {
        override fun run() {
            fetchAndUpdateAsync(scheduleNext = true, force = false)
        }
    }

    private val promoteRunnable = object : Runnable {
        override fun run() {
            renderFromLatest()
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        ensureChannels(this)
        cancelLegacyAlertNotification()
        lastToolSwapKey = Z1Prefs.getLastToolSwapKey(applicationContext)
        lastToolSwapWaiting = lastToolSwapKey.isNotEmpty()
        try {
            ContextCompat.registerReceiver(
                this,
                screenOnReceiver,
                IntentFilter(Intent.ACTION_SCREEN_ON),
                ContextCompat.RECEIVER_NOT_EXPORTED,
            )
            screenReceiverRegistered = true
        } catch (_: Exception) {
            screenReceiverRegistered = false
        }
        udpPushListener = Z1UdpPushListener { _, _, _ ->
            // Server restarted or pushed a big CNC event on LAN -> refresh notification & widgets immediately!
            mainHandler.post {
                fetchAndUpdateAsync(scheduleNext = true, force = true)
            }
        }
        udpPushListener?.start()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureChannels(this)
        cancelLegacyAlertNotification()
        when (intent?.action) {
            ACTION_STOP -> {
                Z1Prefs.setPersistentNotifEnabled(applicationContext, false)
                clearActiveAlarm()
                cancelScheduledAlarmPoll()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_TOGGLE_ALARM -> {
                val nextEnabled = !Z1Prefs.isToolChangeAlarmEnabled(applicationContext)
                Z1Prefs.setToolChangeAlarmEnabled(applicationContext, nextEnabled)
                if (!nextEnabled && activeAlarmKind == AlarmKind.TOOL_SWAP) {
                    clearActiveAlarm()
                }
                val cached = latestSnap ?: Z1Prefs.getCachedSnapshot(applicationContext)
                latestSnap = cached
                publishCurrent(asForeground = true)
                return START_STICKY
            }
            ACTION_TOGGLE_FINISH_ALARM -> {
                val nextEnabled = !Z1Prefs.isJobFinishAlarmEnabled(applicationContext)
                Z1Prefs.setJobFinishAlarmEnabled(applicationContext, nextEnabled)
                if (!nextEnabled && activeAlarmKind == AlarmKind.JOB_FINISH) {
                    clearActiveAlarm()
                }
                val cached = latestSnap ?: Z1Prefs.getCachedSnapshot(applicationContext)
                latestSnap = cached
                publishCurrent(asForeground = true)
                return START_STICKY
            }
            ACTION_SILENCE_ALARM -> {
                clearActiveAlarm()
                val cached = latestSnap ?: Z1Prefs.getCachedSnapshot(applicationContext)
                latestSnap = cached
                publishCurrent(asForeground = true)
                return START_STICKY
            }
            ACTION_REFRESH -> {
                val cached = latestSnap ?: Z1Prefs.getCachedSnapshot(applicationContext)
                latestSnap = cached
                publishCurrent(asForeground = true)
                fetchAndUpdateAsync(scheduleNext = true, force = true)
                return START_STICKY
            }
            ACTION_POLL_TICK -> {
                val cached = latestSnap ?: Z1Prefs.getCachedSnapshot(applicationContext)
                latestSnap = cached
                publishCurrent(asForeground = true)
                fetchAndUpdateAsync(scheduleNext = true, force = false)
                return START_STICKY
            }
            ACTION_SYNC_CACHE -> {
                val appCtx = applicationContext
                val cached = Z1Prefs.getCachedSnapshot(appCtx)
                val lastOk = Z1Prefs.wasLastFetchSuccess(appCtx)
                val hasNet = Z1SummaryClient.isNetworkConnected(appCtx)
                latestSnap = if (cached != null && lastOk && hasNet) {
                    cached
                } else {
                    Z1SummaryClient.offlineSnapshot(
                        error = Z1Prefs.getLastFetchError(appCtx).ifEmpty { "Offline" },
                        viaRemote = cached?.viaRemote ?: false,
                        sourceEndpoint = cached?.sourceEndpoint.orEmpty(),
                    )
                }
                updateAlarmStateFromSnapshot(latestSnap)
                publishCurrent(asForeground = true)
                scheduleNextPoll(latestSnap)
                return START_STICKY
            }
            else -> {
                val cached = latestSnap ?: Z1Prefs.getCachedSnapshot(applicationContext)
                latestSnap = cached
                publishCurrent(asForeground = true)
                fetchAndUpdateAsync(scheduleNext = true, force = false)
                return START_STICKY
            }
        }
    }

    override fun onDestroy() {
        mainHandler.removeCallbacks(pollRunnable)
        mainHandler.removeCallbacks(promoteRunnable)
        cancelScheduledAlarmPoll()
        if (screenReceiverRegistered) {
            try {
                unregisterReceiver(screenOnReceiver)
            } catch (_: Exception) {
            }
            screenReceiverRegistered = false
        }
        udpPushListener?.stop()
        udpPushListener = null
        pollExecutor.shutdownNow()
        super.onDestroy()
    }

    private fun startAsForeground(notification: Notification) {
        val fgsType = if (Build.VERSION.SDK_INT >= 34) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
        } else {
            0
        }
        ServiceCompat.startForeground(this, NOTIF_ID_STATUS, notification, fgsType)
    }

    private fun fetchAndUpdateAsync(scheduleNext: Boolean, force: Boolean = false) {
        val nowMs = System.currentTimeMillis()
        if (!force && (nowMs - lastFetchCompletedAtMs) in 0L until 2_500L) {
            if (scheduleNext) {
                scheduleNextPoll(latestSnap)
            }
            return
        }
        if (!fetchInFlight.compareAndSet(false, true)) return
        val appCtx = applicationContext
        pollExecutor.execute {
            try {
                val snap = Z1SummaryClient.fetchSummary(appCtx)
                latestSnap = snap
                lastFetchCompletedAtMs = System.currentTimeMillis()
                Z1WidgetProvider.syncWidgetsFromApp(appCtx, snap)
                mainHandler.post {
                    updateAlarmStateFromSnapshot(snap)
                    renderFromLatest()
                    if (scheduleNext) {
                        scheduleNextPoll(snap)
                    }
                }
            } finally {
                fetchInFlight.set(false)
            }
        }
    }

    private fun renderFromLatest() {
        publishCurrent(asForeground = false)
    }

    private fun publishCurrent(asForeground: Boolean) {
        cancelLegacyAlertNotification()
        val (notif, model, channelId) = buildNotificationWithModel(latestSnap)
        val channelChanged = lastPostedChannelId != null && lastPostedChannelId != channelId
        val shouldBurst = alarmNeedsSoundBurst
        alarmNeedsSoundBurst = false
        lastPostedChannelId = channelId

        if (asForeground || channelChanged || shouldBurst) {
            startAsForeground(notif)
        } else {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            nm?.notify(NOTIF_ID_STATUS, notif)
        }

        // Schedule exact promotion wakeup when crossing into the user's countdown threshold
        mainHandler.removeCallbacks(promoteRunnable)
        val promoteIn = model.promoteInSec
        if (activeAlarmKind == AlarmKind.NONE && !model.promoteToActive && promoteIn != null && promoteIn > 0) {
            mainHandler.postDelayed(promoteRunnable, (promoteIn.toLong() + 1L) * 1000L)
        }
    }

    private fun pollTickPendingIntent(): PendingIntent {
        val intent = Intent(applicationContext, Z1MonitorNotificationService::class.java).apply {
            action = ACTION_POLL_TICK
        }
        return if (Build.VERSION.SDK_INT >= 26) {
            PendingIntent.getForegroundService(
                applicationContext,
                106,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        } else {
            PendingIntent.getService(
                applicationContext,
                106,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        }
    }

    private fun cancelScheduledAlarmPoll() {
        val am = getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
        am.cancel(pollTickPendingIntent())
    }

    private fun scheduleNextPoll(snap: Z1SummarySnapshot?) {
        mainHandler.removeCallbacks(pollRunnable)
        cancelScheduledAlarmPoll()
        val delayMs = computePollDelayMs(snap)
        mainHandler.postDelayed(pollRunnable, delayMs)

        // Pair Handler with Doze-safe AlarmManager wakeup during active cuts, tool-change waits,
        // and server-restart recovery so status updates and clears even when the screen is off.
        if (delayMs <= 120_000L) {
            val am = getSystemService(Context.ALARM_SERVICE) as? AlarmManager
            if (am != null) {
                try {
                    am.setAndAllowWhileIdle(
                        AlarmManager.ELAPSED_REALTIME_WAKEUP,
                        SystemClock.elapsedRealtime() + delayMs,
                        pollTickPendingIntent(),
                    )
                } catch (_: Exception) {
                }
            }
        }
    }

    private fun computePollDelayMs(snap: Z1SummarySnapshot?): Long {
        val appCtx = applicationContext
        return Z1NotificationFormatter.computeServicePollDelayMs(
            networkConnected = Z1SummaryClient.isNetworkConnected(appCtx),
            onWifi = Z1SummaryClient.isOnWifi(appCtx),
            snap = snap,
            lastActiveSeenMs = Z1Prefs.getLastActiveSeenMs(appCtx),
        )
    }

    private fun clearActiveAlarm() {
        activeAlarmKind = AlarmKind.NONE
        activeAlarmTitle = ""
        activeAlarmBody = ""
        alarmNeedsSoundBurst = false
        cancelLegacyAlertNotification()
    }

    private fun updateAlarmStateFromSnapshot(snap: Z1SummarySnapshot?) {
        val appCtx = applicationContext
        val reachable = snap != null && snap.reachable
        val connected = reachable && snap!!.connected
        val stLow = if (connected) snap!!.state.lowercase(Locale.US) else ""
        val waitingNow = connected && (snap!!.tcWait || stLow == "tool")
        val runningNow = connected && stLow == "run" && !waitingNow
        val activeNow = connected && (waitingNow || stLow in setOf("run", "hold", "pause", "wait", "door"))

        if (activeNow) {
            Z1Prefs.setLastActiveSeenMs(appCtx, System.currentTimeMillis())
        }

        // If server is unreachable right now (e.g. brief restart), preserve lastToolSwapKey
        // so reconnecting into the exact same tool change does not double-ring.
        if (!reachable) {
            return
        }

        val prevWaiting = lastToolSwapWaiting
        val prevSwapKey = lastToolSwapKey
        val prevRunning = lastWasRunning
        val prevPct = lastRunningPct
        val prevRem = lastRunningRemSec
        val prevJob = lastRunningJobName

        if (waitingNow && snap != null) {
            val nowSwapKey = Z1NotificationFormatter.buildToolSwapKey(snap)
            lastToolSwapWaiting = true
            lastToolSwapKey = nowSwapKey
            Z1Prefs.setLastToolSwapKey(appCtx, nowSwapKey)
            if (activeAlarmKind == AlarmKind.JOB_FINISH) {
                clearActiveAlarm()
            }

            val toolAlarmEnabled = Z1Prefs.isToolChangeAlarmEnabled(appCtx)
            if (Z1NotificationFormatter.shouldTriggerToolSwapAlarm(
                    prevWaiting = prevWaiting,
                    nowWaiting = true,
                    alarmEnabled = toolAlarmEnabled,
                    prevSwapKey = prevSwapKey,
                    nowSwapKey = nowSwapKey,
                )
            ) {
                val model = Z1NotificationFormatter.buildModel(
                    snap = snap,
                    cachedSnap = Z1Prefs.getCachedSnapshot(appCtx),
                    use24h = Z1Prefs.isUse24h(appCtx),
                    durFmt = Z1Prefs.getDurationFormat(appCtx),
                    promoteMinutes = Z1Prefs.getNotifPromoteMinutes(appCtx),
                    toolAlarmEnabled = toolAlarmEnabled,
                    finishAlarmEnabled = Z1Prefs.isJobFinishAlarmEnabled(appCtx),
                )
                val alertText = model.toolSwapAlertText ?: return
                activeAlarmKind = AlarmKind.TOOL_SWAP
                activeAlarmTitle = model.title
                activeAlarmBody = alertText
                activeAlarmColor = Z1NotificationFormatter.COLOR_RED
                alarmNeedsSoundBurst = true
            }
            return
        }

        // Machine is NOT waiting on a tool swap (resumed Run, Idle, Hold, Alarm, or Disconnected):
        // unconditionally clear any tool-swap alarm and dedup key so future swaps always fire cleanly!
        lastToolSwapWaiting = false
        if (lastToolSwapKey.isNotEmpty()) {
            lastToolSwapKey = ""
            Z1Prefs.setLastToolSwapKey(appCtx, "")
        }
        if (activeAlarmKind == AlarmKind.TOOL_SWAP) {
            clearActiveAlarm()
        }

        val spWaitingNow = connected && snap != null && snap.spWait
        val prevSpWaiting = lastScheduledPauseWaiting
        val prevSpKey = lastScheduledPauseKey
        if (spWaitingNow && snap != null) {
            val nowSpKey = Z1NotificationFormatter.buildScheduledPauseKey(snap)
            lastScheduledPauseWaiting = true
            lastScheduledPauseKey = nowSpKey
            if (activeAlarmKind == AlarmKind.JOB_FINISH) {
                clearActiveAlarm()
            }
            val alarmEnabled = Z1Prefs.isToolChangeAlarmEnabled(appCtx)
            if (Z1NotificationFormatter.shouldTriggerScheduledPauseAlarm(
                    prevWaiting = prevSpWaiting,
                    nowWaiting = true,
                    alarmEnabled = alarmEnabled,
                    prevKey = prevSpKey,
                    nowKey = nowSpKey,
                )
            ) {
                val doneOp = snap.spOp.ifBlank { snap.op.ifBlank { "Operation" } }
                activeAlarmKind = AlarmKind.SCHEDULED_PAUSE
                activeAlarmTitle = "⏸ PAUSED AFTER $doneOp"
                activeAlarmBody = "Completed $doneOp on Makera Z1. Spindle stopped & Z retracted — inspect to Resume or Abort."
                activeAlarmColor = Z1NotificationFormatter.COLOR_AMBER
                alarmNeedsSoundBurst = true
            }
            return
        }
        lastScheduledPauseWaiting = false
        lastScheduledPauseKey = ""
        if (activeAlarmKind == AlarmKind.SCHEDULED_PAUSE) {
            clearActiveAlarm()
        }

        if (runningNow && snap != null) {
            lastWasRunning = true
            lastRunningPct = snap.pct
            lastRunningRemSec = snap.remSec
            if (snap.job.isNotBlank()) lastRunningJobName = snap.job
            if (activeAlarmKind == AlarmKind.JOB_FINISH) {
                clearActiveAlarm()
            }
            return
        }

        if (connected && stLow == "idle") {
            lastWasRunning = false
            lastRunningPct = 0
            lastRunningRemSec = 0
        }

        val finishAlarmEnabled = Z1Prefs.isJobFinishAlarmEnabled(appCtx)
        if (snap != null && Z1NotificationFormatter.shouldTriggerJobFinishAlarm(
                prevWasRunning = prevRunning,
                prevPct = prevPct,
                prevRemSec = prevRem,
                nowConnected = connected,
                nowState = snap.state,
                nowToolWait = false,
                finishAlarmEnabled = finishAlarmEnabled,
            )
        ) {
            val jobTitle = prevJob.ifBlank { snap.job.ifBlank { "Makera Z1 job" } }
            activeAlarmKind = AlarmKind.JOB_FINISH
            activeAlarmTitle = "JOB FINISHED · $jobTitle"
            activeAlarmBody = "$jobTitle completed on Makera Z1."
            activeAlarmColor = Z1NotificationFormatter.COLOR_GREEN
            alarmNeedsSoundBurst = true
        }
    }

    private fun cancelLegacyAlertNotification() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
        nm?.cancel(NOTIF_ID_TOOL_ALERT)
    }

    private fun bindCustomViews(model: Z1NotificationModel, elapsedNowMs: Long): Pair<RemoteViews, RemoteViews> {
        val collapsed = RemoteViews(packageName, R.layout.notif_z1_collapsed)
        val expanded = RemoteViews(packageName, R.layout.notif_z1_expanded)

        fun applyRows(rv: RemoteViews, isExpanded: Boolean) {
            if (model.swapRowVisible) {
                rv.setViewVisibility(R.id.notif_row_swap, View.VISIBLE)
                rv.setTextViewText(
                    R.id.notif_swap_label,
                    if (isExpanded) model.swapLabelLong else model.swapLabelShort,
                )
                val sRem = model.swapRemSec
                if (sRem != null && sRem > 0 && model.isCountingDown) {
                    rv.setViewVisibility(R.id.notif_swap_chrono, View.VISIBLE)
                    rv.setViewVisibility(R.id.notif_swap_static, View.GONE)
                    rv.setChronometerCountDown(R.id.notif_swap_chrono, true)
                    rv.setChronometer(R.id.notif_swap_chrono, elapsedNowMs + sRem * 1000L, null, true)
                } else {
                    rv.setViewVisibility(R.id.notif_swap_chrono, View.GONE)
                    if (!model.swapStaticText.isNullOrBlank()) {
                        rv.setViewVisibility(R.id.notif_swap_static, View.VISIBLE)
                        rv.setTextViewText(R.id.notif_swap_static, model.swapStaticText)
                    } else {
                        rv.setViewVisibility(R.id.notif_swap_static, View.GONE)
                    }
                }
            } else {
                rv.setViewVisibility(R.id.notif_row_swap, View.GONE)
            }

            rv.setTextViewText(
                R.id.notif_finish_label,
                if (isExpanded) model.finishLabelLong else model.finishLabelShort,
            )
            val fRem = model.finishRemSec
            if (fRem != null && fRem > 0 && model.isCountingDown) {
                rv.setViewVisibility(R.id.notif_finish_chrono, View.VISIBLE)
                rv.setViewVisibility(R.id.notif_finish_static, View.GONE)
                rv.setChronometerCountDown(R.id.notif_finish_chrono, true)
                rv.setChronometer(R.id.notif_finish_chrono, elapsedNowMs + fRem * 1000L, null, true)
            } else {
                rv.setViewVisibility(R.id.notif_finish_chrono, View.GONE)
                if (!model.finishStaticText.isNullOrBlank()) {
                    rv.setViewVisibility(R.id.notif_finish_static, View.VISIBLE)
                    rv.setTextViewText(R.id.notif_finish_static, model.finishStaticText)
                } else {
                    rv.setViewVisibility(R.id.notif_finish_static, View.GONE)
                }
            }
        }

        applyRows(collapsed, isExpanded = false)
        applyRows(expanded, isExpanded = true)

        expanded.setTextViewText(R.id.notif_job_detail, model.jobDetailText)
        if (model.progressPct != null) {
            expanded.setViewVisibility(R.id.notif_progress, View.VISIBLE)
            expanded.setProgressBar(R.id.notif_progress, 100, model.progressPct.coerceIn(0, 100), false)
        } else {
            expanded.setViewVisibility(R.id.notif_progress, View.GONE)
        }

        return Pair(collapsed, expanded)
    }

    private fun buildNotificationWithModel(snap: Z1SummarySnapshot?): Triple<Notification, Z1NotificationModel, String> {
        val appCtx = applicationContext
        val nowMs = System.currentTimeMillis()
        val elapsedNowMs = SystemClock.elapsedRealtime()
        val cachedSnap = if (snap != null && snap.reachable) snap else Z1Prefs.getCachedSnapshot(appCtx)
        val toolAlarmEnabled = Z1Prefs.isToolChangeAlarmEnabled(appCtx)
        val finishAlarmEnabled = Z1Prefs.isJobFinishAlarmEnabled(appCtx)
        val model = Z1NotificationFormatter.buildModel(
            snap = snap,
            cachedSnap = cachedSnap,
            use24h = Z1Prefs.isUse24h(appCtx),
            durFmt = Z1Prefs.getDurationFormat(appCtx),
            nowMs = nowMs,
            promoteMinutes = Z1Prefs.getNotifPromoteMinutes(appCtx),
            toolAlarmEnabled = toolAlarmEnabled,
            finishAlarmEnabled = finishAlarmEnabled,
        )

        val openPending = buildOpenAppPendingIntent(this)
        val refreshIntent = Intent(this, Z1MonitorNotificationService::class.java).apply {
            action = ACTION_REFRESH
        }
        val refreshPending = PendingIntent.getService(
            this,
            101,
            refreshIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val stopIntent = Intent(this, Z1MonitorNotificationService::class.java).apply {
            action = ACTION_STOP
        }
        val stopPending = PendingIntent.getService(
            this,
            102,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        // Single-notification alarm mode: upgrade NOTIF_ID_STATUS directly to CHANNEL_TOOL_ALARM
        // instead of ever posting a second concurrent notification!
        if (activeAlarmKind != AlarmKind.NONE) {
            val silenceIntent = Intent(this, Z1MonitorNotificationService::class.java).apply {
                action = ACTION_SILENCE_ALARM
            }
            val silencePending = PendingIntent.getService(
                this,
                104,
                silenceIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            val alarmSound = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
                ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
            val title = activeAlarmTitle.ifBlank { model.title }
            val body = activeAlarmBody.ifBlank { model.toolSwapAlertText ?: model.contentText }
            val alarmNotif = NotificationCompat.Builder(this, CHANNEL_TOOL_ALARM)
                .setSmallIcon(R.drawable.ic_z1_stat)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(NotificationCompat.BigTextStyle().bigText(body))
                .setColor(activeAlarmColor)
                .setOngoing(true)
                .setOnlyAlertOnce(!alarmNeedsSoundBurst)
                .setSound(alarmSound)
                .setVibrate(ALARM_VIBRATION_PATTERN)
                .setPriority(NotificationCompat.PRIORITY_MAX)
                .setCategory(NotificationCompat.CATEGORY_ALARM)
                .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
                .setContentIntent(openPending)
                .addAction(0, "Silence Alarm", silencePending)
                .addAction(0, "Refresh", refreshPending)
                .addAction(0, "Dismiss", stopPending)
                .build()
            alarmNotif.flags = alarmNotif.flags or Notification.FLAG_INSISTENT
            return Triple(alarmNotif, model, CHANNEL_TOOL_ALARM)
        }

        val channelId = if (model.promoteToActive) CHANNEL_STATUS_PROMINENT else CHANNEL_STATUS_SILENT
        // Context-aware toggle: controls Swap Alarm when a tool change is upcoming/waiting,
        // and Finish Alarm when on the final tool with no more swaps left.
        val isFinalToolPhase = !model.swapRowVisible && (model.finishRemSec ?: 0) > 0
        val activeAlarmEnabled = if (isFinalToolPhase) finishAlarmEnabled else toolAlarmEnabled
        val activeToggleAction = if (isFinalToolPhase) ACTION_TOGGLE_FINISH_ALARM else ACTION_TOGGLE_ALARM
        val activeToggleLabel = if (isFinalToolPhase) {
            if (finishAlarmEnabled) "🔔 Finish Alarm: ON" else "🔕 Finish Alarm: OFF"
        } else {
            if (toolAlarmEnabled) "🔔 Swap Alarm: ON" else "🔕 Swap Alarm: OFF"
        }

        val toggleAlarmIntent = Intent(this, Z1MonitorNotificationService::class.java).apply {
            action = activeToggleAction
        }
        val toggleAlarmPending = PendingIntent.getService(
            this,
            if (isFinalToolPhase) 105 else 103,
            toggleAlarmIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val (collapsedView, expandedView) = bindCustomViews(model, elapsedNowMs)
        val alarmBadge = if (activeAlarmEnabled) "🔔" else "🔕"
        val effectiveSubText = if (!model.subText.isNullOrBlank()) {
            "${model.subText} · $alarmBadge"
        } else {
            alarmBadge
        }

        val builder = NotificationCompat.Builder(this, channelId)
            .setSmallIcon(R.drawable.ic_z1_stat)
            .setContentTitle(model.title)
            .setContentText(model.contentText)
            .setStyle(NotificationCompat.DecoratedCustomViewStyle())
            .setCustomContentView(collapsedView)
            .setCustomBigContentView(expandedView)
            .setColor(model.accentColor)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setPriority(
                if (model.promoteToActive) NotificationCompat.PRIORITY_DEFAULT else NotificationCompat.PRIORITY_LOW,
            )
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setCategory(NotificationCompat.CATEGORY_STATUS)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .setContentIntent(openPending)
            .addAction(0, activeToggleLabel, toggleAlarmPending)
            .addAction(0, "Refresh", refreshPending)
            .addAction(0, "Dismiss", stopPending)

        builder.setSubText(effectiveSubText)
        if (model.isCountingDown && model.headerChronoTargetMs != null) {
            builder.setShowWhen(true)
            builder.setWhen(model.headerChronoTargetMs)
            builder.setUsesChronometer(true)
            builder.setChronometerCountDown(true)
        } else {
            builder.setShowWhen(false)
            builder.setUsesChronometer(false)
        }
        return Triple(builder.build(), model, channelId)
    }

    companion object {
        const val CHANNEL_STATUS_SILENT = "z1_live_status"
        const val CHANNEL_STATUS_PROMINENT = "z1_live_soon"
        const val CHANNEL_TOOL_ALARM = "z1_tool_alarm_v1"
        const val NOTIF_ID_STATUS = 4101
        const val NOTIF_ID_TOOL_ALERT = 4102 // Legacy ID — always cancelled, never posted

        const val ACTION_START = "com.z1monitor.widget.NOTIF_START"
        const val ACTION_REFRESH = "com.z1monitor.widget.NOTIF_REFRESH"
        const val ACTION_POLL_TICK = "com.z1monitor.widget.NOTIF_POLL_TICK"
        const val ACTION_SYNC_CACHE = "com.z1monitor.widget.NOTIF_SYNC_CACHE"
        const val ACTION_TOGGLE_ALARM = "com.z1monitor.widget.NOTIF_TOGGLE_ALARM"
        const val ACTION_TOGGLE_FINISH_ALARM = "com.z1monitor.widget.NOTIF_TOGGLE_FINISH_ALARM"
        const val ACTION_SILENCE_ALARM = "com.z1monitor.widget.NOTIF_SILENCE_ALARM"
        const val ACTION_STOP = "com.z1monitor.widget.NOTIF_STOP"

        private val ALARM_VIBRATION_PATTERN = longArrayOf(0L, 500L, 250L, 500L, 250L, 800L)

        fun ensureChannels(context: Context) {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            val silentChan = NotificationChannel(
                CHANNEL_STATUS_SILENT,
                "Live CNC Status (Silent)",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "Quiet persistent countdown while next tool change / finish is far away"
                setShowBadge(false)
                setSound(null, null)
                enableLights(false)
                enableVibration(false)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }
            val prominentChan = NotificationChannel(
                CHANNEL_STATUS_PROMINENT,
                "Live CNC Countdown (Upcoming)",
                NotificationManager.IMPORTANCE_DEFAULT,
            ).apply {
                description = "Prominent Clock-style live countdown when approaching a tool change or job finish"
                setShowBadge(false)
                setSound(null, null)
                enableLights(false)
                enableVibration(false)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }
            val alarmUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM)
                ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
            val alarmAudioAttrs = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ALARM)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build()
            val alertChan = NotificationChannel(
                CHANNEL_TOOL_ALARM,
                "Tool Change & Finish Alarms",
                NotificationManager.IMPORTANCE_HIGH,
            ).apply {
                description = "Ringing alarms when the Makera Z1 pauses for a tool change or finishes a job"
                setSound(alarmUri, alarmAudioAttrs)
                enableVibration(true)
                vibrationPattern = ALARM_VIBRATION_PATTERN
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
            }
            nm.createNotificationChannel(silentChan)
            nm.createNotificationChannel(prominentChan)
            nm.createNotificationChannel(alertChan)
        }

        fun hasNotificationPermission(context: Context): Boolean {
            if (Build.VERSION.SDK_INT < 33) return true
            return ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS,
            ) == PackageManager.PERMISSION_GRANTED
        }

        fun start(context: Context) {
            if (!Z1Prefs.isPersistentNotifEnabled(context)) return
            if (!hasNotificationPermission(context)) return
            val intent = Intent(context.applicationContext, Z1MonitorNotificationService::class.java).apply {
                action = ACTION_START
            }
            try {
                ContextCompat.startForegroundService(context.applicationContext, intent)
            } catch (_: Exception) {
            }
        }

        fun syncFromApp(context: Context, @Suppress("UNUSED_PARAMETER") snap: Z1SummarySnapshot? = null) {
            val appCtx = context.applicationContext
            if (!Z1Prefs.isPersistentNotifEnabled(appCtx) || !hasNotificationPermission(appCtx)) {
                return
            }
            val intent = Intent(appCtx, Z1MonitorNotificationService::class.java).apply {
                action = ACTION_SYNC_CACHE
            }
            try {
                ContextCompat.startForegroundService(appCtx, intent)
            } catch (_: Exception) {
            }
        }

        fun silenceAlarm(context: Context) {
            val appCtx = context.applicationContext
            val nm = appCtx.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            nm?.cancel(NOTIF_ID_TOOL_ALERT)
            if (!Z1Prefs.isPersistentNotifEnabled(appCtx) || !hasNotificationPermission(appCtx)) {
                return
            }
            val intent = Intent(appCtx, Z1MonitorNotificationService::class.java).apply {
                action = ACTION_SILENCE_ALARM
            }
            try {
                ContextCompat.startForegroundService(appCtx, intent)
            } catch (_: Exception) {
            }
        }

        fun stop(context: Context) {
            val appCtx = context.applicationContext
            val intent = Intent(appCtx, Z1MonitorNotificationService::class.java)
            try {
                appCtx.stopService(intent)
            } catch (_: Exception) {
            }
            val nm = appCtx.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            nm?.cancel(NOTIF_ID_STATUS)
            nm?.cancel(NOTIF_ID_TOOL_ALERT)
        }

        private fun buildOpenAppPendingIntent(context: Context): PendingIntent {
            val intent = Intent(context, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            }
            return PendingIntent.getActivity(
                context,
                100,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        }
    }
}
