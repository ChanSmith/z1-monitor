package com.z1monitor.widget

import android.app.AlarmManager
import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.PowerManager
import android.os.SystemClock
import android.widget.RemoteViews
import java.util.Locale
import java.util.concurrent.Executors

data class WidgetDisplayModel(
    val stateText: String,
    val stateColor: Int,
    val jobText: String,
    val line1Text: String,
    val line1Color: Int,
    val line2Text: String,
    val line2Color: Int,
)

class Z1WidgetProvider : AppWidgetProvider() {

    override fun onUpdate(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetIds: IntArray,
    ) {
        refreshAllWidgetsAsync(context, goAsync())
    }

    override fun onReceive(context: Context, intent: Intent) {
        super.onReceive(context, intent)
        if (intent.action == ACTION_REFRESH) {
            refreshAllWidgetsAsync(context, goAsync())
        }
    }

    override fun onDisabled(context: Context) {
        super.onDisabled(context)
        cancelScheduledRefresh(context)
    }

    companion object {
        const val ACTION_REFRESH = "com.z1monitor.widget.ACTION_REFRESH"
        private const val WIFI_ACTIVE_REFRESH_MS = 60_000L
        private const val CELLULAR_ACTIVE_REFRESH_MS = 180_000L
        private val executor = Executors.newSingleThreadExecutor()

        const val COLOR_AMBER = 0xFFF59E0B.toInt()
        const val COLOR_GREEN = 0xFF10B981.toInt()
        const val COLOR_RED = 0xFFEF4444.toInt()
        const val COLOR_CYAN = 0xFF38BDF8.toInt()
        const val COLOR_MUTED = 0xFF94A3B8.toInt()
        const val COLOR_LIGHT = 0xFFE2E8F0.toInt()

        fun triggerImmediateRefresh(context: Context) {
            val intent = Intent(context, Z1WidgetProvider::class.java).apply {
                action = ACTION_REFRESH
            }
            context.sendBroadcast(intent)
        }

        /**
         * Immediately redraws all placed home-screen widgets from a snapshot just fetched
         * by the App, without making a redundant network round-trip.
         */
        fun syncWidgetsFromApp(context: Context, snap: Z1SummarySnapshot) {
            val appCtx = context.applicationContext
            executor.execute {
                val mgr = AppWidgetManager.getInstance(appCtx)
                val ids = mgr.getAppWidgetIds(ComponentName(appCtx, Z1WidgetProvider::class.java))
                if (ids.isEmpty()) {
                    cancelScheduledRefresh(appCtx)
                    return@execute
                }
                val use24h = Z1Prefs.isUse24h(appCtx)
                val durFmt = Z1Prefs.getDurationFormat(appCtx)
                val cachedSnap = if (snap.reachable) snap else Z1Prefs.getCachedSnapshot(appCtx)
                val effectiveUrl = snap.sourceEndpoint.ifBlank {
                    Z1Prefs.getEffectiveEndpointUrl(
                        appCtx,
                        fallbackViaRemote = cachedSnap?.viaRemote ?: snap.viaRemote,
                    )
                }
                val views = buildRemoteViews(
                    context = appCtx,
                    effectiveUrl = effectiveUrl,
                    use24h = use24h,
                    durFmt = durFmt,
                    snap = snap,
                    cachedSnap = cachedSnap,
                )
                for (id in ids) {
                    mgr.updateAppWidget(id, views)
                }
                val onWifi = Z1SummaryClient.isOnWifi(appCtx)
                applyRefreshSchedule(appCtx, snap, onWifi)
            }
        }

        /**
         * Redraws all placed widgets directly from shared persistent storage (used on App
         * lifecycle transitions such as onStop / going Home).
         */
        fun syncWidgetsFromCache(context: Context) {
            val appCtx = context.applicationContext
            executor.execute {
                val mgr = AppWidgetManager.getInstance(appCtx)
                val ids = mgr.getAppWidgetIds(ComponentName(appCtx, Z1WidgetProvider::class.java))
                if (ids.isEmpty()) {
                    cancelScheduledRefresh(appCtx)
                    return@execute
                }
                val use24h = Z1Prefs.isUse24h(appCtx)
                val durFmt = Z1Prefs.getDurationFormat(appCtx)
                val cachedSnap = Z1Prefs.getCachedSnapshot(appCtx)
                val hasNet = Z1SummaryClient.isNetworkConnected(appCtx)
                val lastOk = Z1Prefs.wasLastFetchSuccess(appCtx)
                val effectiveRemote = Z1Prefs.isEffectiveRemote(
                    appCtx,
                    fallbackViaRemote = cachedSnap?.viaRemote ?: false,
                )
                val effectiveUrl = Z1Prefs.getEffectiveEndpointUrl(
                    appCtx,
                    fallbackViaRemote = effectiveRemote,
                )
                val liveOrOfflineSnap = if (cachedSnap != null && lastOk && hasNet) {
                    cachedSnap
                } else {
                    Z1SummaryClient.offlineSnapshot(
                        error = Z1Prefs.getLastFetchError(appCtx).ifEmpty { "Offline" },
                        viaRemote = effectiveRemote,
                        sourceEndpoint = effectiveUrl,
                    )
                }
                val views = buildRemoteViews(
                    context = appCtx,
                    effectiveUrl = effectiveUrl,
                    use24h = use24h,
                    durFmt = durFmt,
                    snap = liveOrOfflineSnap,
                    cachedSnap = cachedSnap,
                )
                for (id in ids) {
                    mgr.updateAppWidget(id, views)
                }
            }
        }

        private fun refreshAllWidgetsAsync(context: Context, pendingResult: PendingResult?) {
            val appCtx = context.applicationContext
            executor.execute {
                try {
                    val mgr = AppWidgetManager.getInstance(appCtx)
                    val ids = mgr.getAppWidgetIds(ComponentName(appCtx, Z1WidgetProvider::class.java))
                    if (ids.isEmpty()) {
                        cancelScheduledRefresh(appCtx)
                        return@execute
                    }

                    val use24h = Z1Prefs.isUse24h(appCtx)
                    val durFmt = Z1Prefs.getDurationFormat(appCtx)
                    val hasNet = Z1SummaryClient.isNetworkConnected(appCtx)
                    val onWifi = Z1SummaryClient.isOnWifi(appCtx)

                    if (!hasNet) {
                        val cachedSnap = Z1Prefs.getCachedSnapshot(appCtx)
                        val effectiveRemote = Z1Prefs.isEffectiveRemote(
                            appCtx,
                            fallbackViaRemote = cachedSnap?.viaRemote ?: false,
                        )
                        val effectiveUrl = Z1Prefs.getEffectiveEndpointUrl(
                            appCtx,
                            fallbackViaRemote = effectiveRemote,
                        )
                        val attemptedMode = if (effectiveRemote) Z1Prefs.ENDPOINT_REMOTE else Z1Prefs.ENDPOINT_LOCAL
                        Z1Prefs.recordFailedFetch(
                            context = appCtx,
                            error = "No network connection",
                            attemptedMode = attemptedMode,
                            attemptedEndpoint = effectiveUrl,
                            nowMs = System.currentTimeMillis(),
                            onWifi = false,
                        )
                        val offlineSnap = Z1SummaryClient.offlineSnapshot(
                            error = "No network connection",
                            viaRemote = effectiveRemote,
                            sourceEndpoint = effectiveUrl,
                        )
                        val views = buildRemoteViews(
                            context = appCtx,
                            effectiveUrl = effectiveUrl,
                            use24h = use24h,
                            durFmt = durFmt,
                            snap = offlineSnap,
                            cachedSnap = cachedSnap,
                        )
                        for (id in ids) {
                            mgr.updateAppWidget(id, views)
                        }
                        cancelScheduledRefresh(appCtx)
                        return@execute
                    }

                    val snap = Z1SummaryClient.fetchSummary(appCtx)
                    val cachedSnap = if (snap.reachable) snap else Z1Prefs.getCachedSnapshot(appCtx)
                    val effectiveUrl = snap.sourceEndpoint.ifBlank {
                        Z1Prefs.getEffectiveEndpointUrl(
                            appCtx,
                            fallbackViaRemote = cachedSnap?.viaRemote ?: snap.viaRemote,
                        )
                    }
                    val views = buildRemoteViews(
                        context = appCtx,
                        effectiveUrl = effectiveUrl,
                        use24h = use24h,
                        durFmt = durFmt,
                        snap = snap,
                        cachedSnap = cachedSnap,
                    )
                    for (id in ids) {
                        mgr.updateAppWidget(id, views)
                    }

                    applyRefreshSchedule(appCtx, snap, onWifi)
                } finally {
                    pendingResult?.finish()
                }
            }
        }

        private fun applyRefreshSchedule(
            appCtx: Context,
            snap: Z1SummarySnapshot,
            onWifi: Boolean,
        ) {
            val stLow = snap.state.lowercase(Locale.US)
            val isRunning = snap.reachable && snap.connected && stLow == "run"
            val isActiveWifi = snap.reachable && (
                snap.xferActive ||
                    (snap.connected && stLow in setOf("run", "hold", "pause", "tool", "wait", "door"))
                )
            val pm = appCtx.getSystemService(Context.POWER_SERVICE) as? PowerManager
            val screenOn = pm?.isInteractive ?: true

            if (!screenOn) {
                cancelScheduledRefresh(appCtx)
            } else if (onWifi && !snap.viaRemote && isActiveWifi) {
                scheduleNextRefresh(appCtx, WIFI_ACTIVE_REFRESH_MS)
            } else if (isRunning) {
                scheduleNextRefresh(appCtx, CELLULAR_ACTIVE_REFRESH_MS)
            } else {
                // Off-LAN & idle/tool-change/no active job: drastically lower (no alarm loop)
                cancelScheduledRefresh(appCtx)
            }
        }

        fun computeWidgetDisplay(
            effectiveUrl: String,
            use24h: Boolean,
            durFmt: String,
            snap: Z1SummarySnapshot,
            cachedSnap: Z1SummarySnapshot? = null,
            nowMs: Long = System.currentTimeMillis(),
        ): WidgetDisplayModel {
            val endpointShort = Z1SummaryClient.stripUrlScheme(effectiveUrl).ifBlank { "unconfigured" }

            if (!snap.reachable) {
                if (cachedSnap != null) {
                    val ageSec = if (cachedSnap.fetchedAtMs > 0L) {
                        ((nowMs - cachedSnap.fetchedAtMs).coerceAtLeast(0L) / 1000L).toInt()
                    } else {
                        0
                    }
                    val ageStr = Z1SummaryClient.formatCompactAge(ageSec)
                    val cachedStLow = cachedSnap.state.lowercase(Locale.US)
                    val cachedToolWait = cachedSnap.tcWait || cachedStLow == "tool"

                    val (stateText, stateColor) = when {
                        !cachedSnap.connected -> "OFFLINE · DISC" to COLOR_MUTED
                        cachedToolWait -> "OFFLINE · SWAP!" to COLOR_AMBER
                        cachedSnap.remSec > 0 || cachedSnap.pct > 0 ->
                            "OFFLINE · ${cachedSnap.state.uppercase(Locale.US)} ${cachedSnap.pct}%" to COLOR_AMBER
                        else -> "OFFLINE · ${cachedSnap.state.uppercase(Locale.US)}" to COLOR_MUTED
                    }
                    val jobText = cachedSnap.job.ifBlank { "Makera Z1 CNC" }

                    val estRemSec = (cachedSnap.remSec - ageSec).coerceAtLeast(0)
                    val estTcSec = (cachedSnap.tcEtaSec - ageSec).coerceAtLeast(0)
                    val baseEpochMs = if (cachedSnap.fetchedAtMs > 0L) cachedSnap.fetchedAtMs else nowMs

                    val line1Text: String
                    val line1Color: Int
                    val line2Text: String
                    val line2Color = COLOR_MUTED

                    when {
                        cachedSnap.connected && cachedToolWait -> {
                            val tLbl = if (cachedSnap.tcTool > 0) "T${cachedSnap.tcTool}" else "Tool"
                            line1Text = "INSERT $tLbl ($ageStr ago)"
                            line1Color = COLOR_AMBER
                            line2Text = "Offline · $endpointShort"
                        }
                        cachedSnap.connected && cachedSnap.tcHas && estTcSec > 0 -> {
                            val etaWall = Z1SummaryClient.formatWallClockAt(
                                baseEpochMs + cachedSnap.tcEtaSec * 1000L,
                                use24h,
                            )
                            val doneWall = Z1SummaryClient.formatWallClockAt(
                                baseEpochMs + cachedSnap.remSec * 1000L,
                                use24h,
                            )
                            val tLbl = if (cachedSnap.tcTool > 0) "T${cachedSnap.tcTool}" else "Tool"
                            line1Text = "~Swap $tLbl @ $etaWall · ~Done $doneWall"
                            line1Color = COLOR_AMBER
                            line2Text = "Cached $ageStr ago · $endpointShort"
                        }
                        cachedSnap.connected && cachedSnap.remSec > 0 && estRemSec > 0 -> {
                            val doneWall = Z1SummaryClient.formatWallClockAt(
                                baseEpochMs + cachedSnap.remSec * 1000L,
                                use24h,
                            )
                            val remDur = Z1SummaryClient.formatDuration(estRemSec, durFmt)
                            line1Text = "~Done @ $doneWall ($remDur)"
                            line1Color = COLOR_AMBER
                            line2Text = "Cached $ageStr ago · $endpointShort"
                        }
                        else -> {
                            val summaryBit = when {
                                !cachedSnap.connected -> "CNC disconnected"
                                cachedSnap.pct > 0 -> "${cachedSnap.state} ${cachedSnap.pct}%"
                                else -> cachedSnap.state
                            }
                            line1Text = "Last: $summaryBit ($ageStr ago)"
                            line1Color = COLOR_LIGHT
                            line2Text = "Offline · $endpointShort"
                        }
                    }

                    return WidgetDisplayModel(
                        stateText = stateText,
                        stateColor = stateColor,
                        jobText = jobText,
                        line1Text = line1Text,
                        line1Color = line1Color,
                        line2Text = line2Text,
                        line2Color = line2Color,
                    )
                }

                return WidgetDisplayModel(
                    stateText = "OFFLINE",
                    stateColor = COLOR_MUTED,
                    jobText = "Tap to configure",
                    line1Text = "Server unreachable",
                    line1Color = COLOR_MUTED,
                    line2Text = endpointShort,
                    line2Color = COLOR_MUTED,
                )
            }

            val stLow = snap.state.lowercase(Locale.US)
            val isToolWait = snap.tcWait || stLow == "tool"
            val isRunning = snap.connected && stLow == "run" && !isToolWait
            val ageSec = if (isRunning && snap.fetchedAtMs > 0L) {
                ((nowMs - snap.fetchedAtMs).coerceAtLeast(0L) / 1000L).toInt()
            } else {
                0
            }
            val liveRemSec = (snap.remSec - ageSec).coerceAtLeast(0)
            val liveTcEtaSec = if (snap.tcHas) (snap.tcEtaSec - ageSec).coerceAtLeast(0) else 0
            val xferActive = snap.xferActive
            val xferIsUpload = snap.xferDir == "upload"
            val xferTag = if (xferActive) {
                "${if (xferIsUpload) "UL" else "DL"} ${snap.xferPct.coerceIn(0, 100)}%"
            } else {
                ""
            }
            val xferColor = if (xferIsUpload) COLOR_AMBER else COLOR_CYAN

            if (xferActive && !isToolWait && !isRunning) {
                val stageLow = snap.xferStage.lowercase(Locale.US)
                val line1 = when {
                    stageLow == "checking_md5" -> "Checking MD5…"
                    stageLow == "starting" -> "Starting job…"
                    xferIsUpload || stageLow == "uploading" -> "Uploading ${snap.xferPct.coerceIn(0, 100)}%"
                    else -> "Downloading ${snap.xferPct.coerceIn(0, 100)}%"
                }
                val bytesStr = Z1SummaryClient.formatTransferBytes(snap.xferBytesDone, snap.xferBytesTotal)
                val line2 = bytesStr.ifBlank {
                    if (snap.viaRemote) "SD Transfer · Remote" else "SD Transfer"
                }
                return WidgetDisplayModel(
                    stateText = xferTag,
                    stateColor = if (stageLow == "starting") COLOR_GREEN else xferColor,
                    jobText = snap.xferFile.ifBlank { snap.job.ifBlank { "Makera Z1 CNC" } },
                    line1Text = line1,
                    line1Color = if (stageLow == "starting") COLOR_GREEN else xferColor,
                    line2Text = line2,
                    line2Color = COLOR_LIGHT,
                )
            }

            val stateText: String
            val stateColor: Int
            when {
                !snap.connected -> {
                    stateText = "DISCONNECTED"
                    stateColor = COLOR_MUTED
                }
                isToolWait -> {
                    stateText = if (xferActive) "TOOL SWAP! · $xferTag" else "TOOL SWAP!"
                    stateColor = COLOR_RED
                }
                else -> {
                    val upState = snap.state.uppercase(Locale.US)
                    val pctPart = if (snap.remSec > 0 || snap.pct > 0) " · ${snap.pct}%" else ""
                    val ovPart = if (xferActive) {
                        " · $xferTag"
                    } else if (snap.remSec > 0) {
                        "  F${snap.feedOv} S${snap.spindleOv}"
                    } else {
                        ""
                    }
                    stateText = "$upState$pctPart$ovPart"
                    stateColor = if (stLow == "run") COLOR_GREEN else COLOR_AMBER
                }
            }

            val jobText = if (snap.job.isNotBlank()) snap.job else "Makera Z1 CNC"

            val line1Text: String
            val line1Color: Int
            val line2Text: String
            val line2Color: Int

            when {
                !snap.connected -> {
                    line1Text = "CNC disconnected"
                    line1Color = COLOR_MUTED
                    line2Text = if (snap.viaRemote) "Remote · Open Monitor" else "Tap to open Monitor"
                    line2Color = COLOR_MUTED
                }
                isToolWait -> {
                    val tLbl = if (snap.tcTool > 0) "T${snap.tcTool}" else "Tool"
                    line1Text = "INSERT $tLbl NOW"
                    line1Color = COLOR_RED
                    line2Text = snap.tcName.ifBlank { "Paused for tool swap" }
                    line2Color = COLOR_LIGHT
                }
                snap.tcHas -> {
                    val etaWall = Z1SummaryClient.formatWallClockAt(nowMs + liveTcEtaSec * 1000L, use24h)
                    val etaDur = Z1SummaryClient.formatDuration(liveTcEtaSec, durFmt)
                    val tLbl = if (snap.tcTool > 0) "T${snap.tcTool}" else "Tool"
                    line1Text = "Swap $tLbl @ $etaWall ($etaDur)"
                    line1Color = COLOR_AMBER

                    val doneWall = Z1SummaryClient.formatWallClockAt(nowMs + liveRemSec * 1000L, use24h)
                    val remDur = Z1SummaryClient.formatDuration(liveRemSec, durFmt)
                    line2Text = "Done @ $doneWall ($remDur)"
                    line2Color = COLOR_LIGHT
                }
                liveRemSec > 0 -> {
                    val doneWall = Z1SummaryClient.formatWallClockAt(nowMs + liveRemSec * 1000L, use24h)
                    val remDur = Z1SummaryClient.formatDuration(liveRemSec, durFmt)
                    line1Text = "Done @ $doneWall"
                    line1Color = COLOR_GREEN
                    line2Text = "Left $remDur"
                    line2Color = COLOR_LIGHT
                }
                else -> {
                    line1Text = "Idle"
                    line1Color = COLOR_LIGHT
                    line2Text = if (snap.viaRemote) "Ready · Remote" else "Ready"
                    line2Color = COLOR_MUTED
                }
            }

            return WidgetDisplayModel(
                stateText = stateText,
                stateColor = stateColor,
                jobText = jobText,
                line1Text = line1Text,
                line1Color = line1Color,
                line2Text = line2Text,
                line2Color = line2Color,
            )
        }

        private fun buildRemoteViews(
            context: Context,
            effectiveUrl: String,
            use24h: Boolean,
            durFmt: String,
            snap: Z1SummarySnapshot,
            cachedSnap: Z1SummarySnapshot?,
        ): RemoteViews {
            val views = RemoteViews(context.packageName, R.layout.widget_z1_row)
            val model = computeWidgetDisplay(
                effectiveUrl = effectiveUrl,
                use24h = use24h,
                durFmt = durFmt,
                snap = snap,
                cachedSnap = cachedSnap,
            )

            views.setTextViewText(R.id.tv_state, model.stateText)
            views.setTextColor(R.id.tv_state, model.stateColor)
            views.setTextViewText(R.id.tv_job, model.jobText)
            views.setTextViewText(R.id.tv_tool_change, model.line1Text)
            views.setTextColor(R.id.tv_tool_change, model.line1Color)
            views.setTextViewText(R.id.tv_completion, model.line2Text)
            views.setTextColor(R.id.tv_completion, model.line2Color)

            // Refresh button broadcast
            val refreshIntent = Intent(context, Z1WidgetProvider::class.java).apply {
                action = ACTION_REFRESH
            }
            val refreshPi = PendingIntent.getBroadcast(
                context,
                1001,
                refreshIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            views.setOnClickPendingIntent(R.id.btn_refresh, refreshPi)

            // Card tap opens the native Z1 Monitor app directly
            val cardIntent = Intent(context, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
            }
            val cardPi = PendingIntent.getActivity(
                context,
                1002,
                cardIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            views.setOnClickPendingIntent(R.id.widget_left, cardPi)
            views.setOnClickPendingIntent(R.id.widget_right, cardPi)

            return views
        }

        private fun refreshPendingIntent(context: Context): PendingIntent {
            val intent = Intent(context, Z1WidgetProvider::class.java).apply {
                action = ACTION_REFRESH
            }
            return PendingIntent.getBroadcast(
                context,
                1003,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        }

        private fun scheduleNextRefresh(context: Context, delayMs: Long) {
            val alarm = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
            alarm.setAndAllowWhileIdle(
                AlarmManager.ELAPSED_REALTIME,
                SystemClock.elapsedRealtime() + delayMs,
                refreshPendingIntent(context),
            )
        }

        private fun cancelScheduledRefresh(context: Context) {
            val alarm = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
            alarm.cancel(refreshPendingIntent(context))
        }
    }
}
