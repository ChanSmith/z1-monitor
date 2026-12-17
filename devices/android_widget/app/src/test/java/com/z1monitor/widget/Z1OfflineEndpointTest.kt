package com.z1monitor.widget

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Z1OfflineEndpointTest {

    private val lanUrl = "http://192.168.1.50:8421"
    private val remoteUrl = "https://z1.example.com:8443"
    private val validFp = "a".repeat(64)

    @Test
    fun offWifiCellularUsesRemoteImmediatelyWithoutPrivateLanTimeout() {
        val plan = Z1SummaryClient.buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = validFp,
            activeEndpoint = Z1Prefs.ENDPOINT_LOCAL,
            onWifi = false,
            hasVpn = false,
            nowMs = 1_000_000L,
            lastLanProbeMs = 0L,
            lastSeenOnWifi = true,
        )
        assertEquals(Z1Prefs.ENDPOINT_REMOTE, plan.primaryMode)
        assertEquals(remoteUrl, plan.primaryUrl)
        assertNull(plan.fallbackMode)
        assertFalse(plan.isLanRecoveryProbe)
    }

    @Test
    fun offWifiWithVpnTriesRemoteFirstWithLanFallback() {
        val plan = Z1SummaryClient.buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = validFp,
            activeEndpoint = Z1Prefs.ENDPOINT_LOCAL,
            onWifi = false,
            hasVpn = true,
            nowMs = 1_000_000L,
            lastLanProbeMs = 0L,
            lastSeenOnWifi = false,
        )
        assertEquals(Z1Prefs.ENDPOINT_REMOTE, plan.primaryMode)
        assertEquals(Z1Prefs.ENDPOINT_LOCAL, plan.fallbackMode)
    }

    @Test
    fun stickyRemoteStaysOnRemoteWhenReopeningAppOnExternalWifi() {
        val probeTime = 1_000_000L
        val reopenTime = probeTime + 25_000L // 25s later (well inside 5 min window)
        val plan = Z1SummaryClient.buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = validFp,
            activeEndpoint = Z1Prefs.ENDPOINT_REMOTE,
            onWifi = true,
            hasVpn = false,
            nowMs = reopenTime,
            lastLanProbeMs = probeTime,
            lastSeenOnWifi = true,
        )
        assertEquals(Z1Prefs.ENDPOINT_REMOTE, plan.primaryMode)
        assertEquals(remoteUrl, plan.primaryUrl)
        assertEquals(Z1Prefs.ENDPOINT_LOCAL, plan.fallbackMode)
        assertFalse(plan.isLanRecoveryProbe)
    }

    @Test
    fun wifiReconnectTriggersGentleLanRecoveryProbeWithRemoteFallback() {
        val plan = Z1SummaryClient.buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = validFp,
            activeEndpoint = Z1Prefs.ENDPOINT_REMOTE,
            onWifi = true,
            hasVpn = false,
            nowMs = 2_000_000L,
            lastLanProbeMs = 1_990_000L,
            lastSeenOnWifi = false, // just transitioned cellular -> Wi-Fi!
        )
        assertEquals(Z1Prefs.ENDPOINT_LOCAL, plan.primaryMode)
        assertEquals(Z1Prefs.ENDPOINT_REMOTE, plan.fallbackMode)
        assertTrue(plan.isLanRecoveryProbe)
    }

    @Test
    fun periodicWifiIntervalTriggersGentleLanRecoveryProbe() {
        val lastProbe = 1_000_000L
        val afterFiveMin = lastProbe + Z1Prefs.LAN_RECOVERY_PROBE_INTERVAL_MS + 1_000L
        val plan = Z1SummaryClient.buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = validFp,
            activeEndpoint = Z1Prefs.ENDPOINT_REMOTE,
            onWifi = true,
            hasVpn = false,
            nowMs = afterFiveMin,
            lastLanProbeMs = lastProbe,
            lastSeenOnWifi = true,
        )
        assertEquals(Z1Prefs.ENDPOINT_LOCAL, plan.primaryMode)
        assertEquals(Z1Prefs.ENDPOINT_REMOTE, plan.fallbackMode)
        assertTrue(plan.isLanRecoveryProbe)
    }

    @Test
    fun privateLanUrlDetectionHandlesRfc1918AndTailscale() {
        assertTrue(Z1SummaryClient.isPrivateLanUrl("http://192.168.1.50:8421"))
        assertTrue(Z1SummaryClient.isPrivateLanUrl("http://10.0.0.12:8421"))
        assertTrue(Z1SummaryClient.isPrivateLanUrl("http://172.20.5.4:8421"))
        assertTrue(Z1SummaryClient.isPrivateLanUrl("http://z1-pc.local:8421"))
        assertTrue(Z1SummaryClient.isPrivateLanUrl("http://cncbox:8421"))
        assertFalse(Z1SummaryClient.isPrivateLanUrl("http://100.84.12.9:8421"))
        assertFalse(Z1SummaryClient.isPrivateLanUrl("https://z1.example.com:8443"))
    }

    @Test
    fun parseSummaryPreservesTelemetryToolsOpsAndRemoteMetadata() {
        val json = """
            {
              "m": true,
              "st": "Run",
              "pct": 42,
              "job": "brass_coin_v2.nc",
              "op": "3D Adaptive Clearing",
              "t": 2,
              "tt": 3,
              "t_name": "1.5mm Flat Endmill",
              "rpm": 12000,
              "ov": 110,
              "sov": 100,
              "elap": 420,
              "rem": 900,
              "tc_wait": false,
              "tc_has": true,
              "tc_eta": 300,
              "tc_t": 3,
              "tc_name": "0.2mm Tapered Ball",
              "tc_left": 1,
              "wx": 12.34,
              "wy": -5.67,
              "wz": -0.85,
              "tools": [{"t": "T2", "name": "1.5mm Flat", "eta": "05:00", "st": 1}],
              "ops": [{"t": 2, "name": "Adaptive", "eta": 300, "done": false, "active": true}]
            }
        """.trimIndent()

        val snap = Z1SummaryClient.parseSummary(
            body = json,
            viaRemote = true,
            fetchedAtMs = 1_700_000_000_000L,
            sourceEndpoint = remoteUrl,
        )
        assertTrue(snap.reachable)
        assertTrue(snap.connected)
        assertTrue(snap.viaRemote)
        assertEquals("brass_coin_v2.nc", snap.job)
        assertEquals(42, snap.pct)
        assertEquals(900, snap.remSec)
        assertEquals(300, snap.tcEtaSec)
        assertEquals(3, snap.tcTool)
        assertEquals(1_700_000_000_000L, snap.fetchedAtMs)
        assertEquals(remoteUrl, snap.sourceEndpoint)
        assertEquals(1, snap.tools.size)
        assertEquals(1, snap.ops.size)
    }

    @Test
    fun widgetPreservesCachedJobAndRemoteEndpointWhenOffline() {
        val fetchedAt = 1_700_000_000_000L
        val cached = Z1SummarySnapshot(
            reachable = true,
            connected = true,
            state = "Run",
            pct = 64,
            job = "silver_medal.nc",
            remSec = 1200,
            tcWait = false,
            tcHas = false,
            tcEtaSec = 0,
            tcTool = 0,
            viaRemote = true,
            fetchedAtMs = fetchedAt,
            sourceEndpoint = remoteUrl,
        )
        val offline = Z1SummaryClient.offlineSnapshot(
            error = "No network connection",
            viaRemote = true,
            sourceEndpoint = remoteUrl,
        )

        val model = Z1WidgetProvider.computeWidgetDisplay(
            effectiveUrl = remoteUrl,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            snap = offline,
            cachedSnap = cached,
            nowMs = fetchedAt + 180_000L, // 3 minutes later
        )

        assertEquals("OFFLINE · RUN 64%", model.stateText)
        assertEquals("silver_medal.nc", model.jobText)
        assertTrue(model.line1Text.startsWith("~Done @ "))
        assertTrue(model.line1Text.contains("(17m00s)"))
        assertEquals("Cached 3m ago · z1.example.com:8443", model.line2Text)
        assertFalse(model.line2Text.contains("192.168."))
    }

    @Test
    fun widgetShowsRemoteEndpointWhenUncachedAndOffWifi() {
        val offline = Z1SummaryClient.offlineSnapshot(
            error = "Remote unreachable",
            viaRemote = true,
            sourceEndpoint = remoteUrl,
        )
        val model = Z1WidgetProvider.computeWidgetDisplay(
            effectiveUrl = remoteUrl,
            use24h = false,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            snap = offline,
            cachedSnap = null,
            nowMs = 1_700_000_000_000L,
        )
        assertEquals("OFFLINE", model.stateText)
        assertEquals("Tap to configure", model.jobText)
        assertEquals("Server unreachable", model.line1Text)
        assertEquals("z1.example.com:8443", model.line2Text)
    }

    @Test
    fun parseSummaryExtractsCompactUploadAndDownloadTransferFields() {
        val ulJson = """
            {
              "m": true,
              "st": "Idle",
              "pct": 0,
              "job": "",
              "rem": 0,
              "xfer": true,
              "xfer_dir": "ul",
              "xfer_pct": 42,
              "xfer_file": "eagle_coin_relief.nc",
              "xfer_stage": "uploading",
              "xfer_done": 1310720,
              "xfer_tot": 3145728
            }
        """.trimIndent()
        val ulSnap = Z1SummaryClient.parseSummary(ulJson, viaRemote = false)
        assertTrue(ulSnap.xferActive)
        assertEquals("upload", ulSnap.xferDir)
        assertEquals("uploading", ulSnap.xferStage)
        assertEquals("eagle_coin_relief.nc", ulSnap.xferFile)
        assertEquals(42, ulSnap.xferPct)
        assertEquals(1_310_720L, ulSnap.xferBytesDone)
        assertEquals(3_145_728L, ulSnap.xferBytesTotal)
        assertTrue(ulSnap.xferCancelable)

        val dlJson = """
            {
              "m": true,
              "st": "Idle",
              "pct": 0,
              "job": "",
              "rem": 0,
              "xfer": true,
              "xfer_dir": "dl",
              "xfer_pct": 65,
              "xfer_file": "reverse_40mm.nc",
              "xfer_stage": "downloading",
              "xfer_done": 655360,
              "xfer_tot": 1048576
            }
        """.trimIndent()
        val dlSnap = Z1SummaryClient.parseSummary(dlJson, viaRemote = false)
        assertTrue(dlSnap.xferActive)
        assertEquals("download", dlSnap.xferDir)
        assertEquals("downloading", dlSnap.xferStage)
        assertEquals("reverse_40mm.nc", dlSnap.xferFile)
        assertEquals(65, dlSnap.xferPct)
        assertFalse(dlSnap.xferCancelable)

        val statusStyleJson = """
            {
              "m": true,
              "st": "Idle",
              "sd_transfer": {
                "active": true,
                "direction": "upload",
                "stage": "starting",
                "filename": "medallion.nc",
                "bytes_transferred": 2097152,
                "bytes_total": 2097152,
                "pct": 100.0,
                "cancelable": false
              }
            }
        """.trimIndent()
        val stSnap = Z1SummaryClient.parseSummary(statusStyleJson, viaRemote = false)
        assertTrue(stSnap.xferActive)
        assertEquals("upload", stSnap.xferDir)
        assertEquals("starting", stSnap.xferStage)
        assertEquals("medallion.nc", stSnap.xferFile)
        assertEquals(100, stSnap.xferPct)
        assertEquals(2_097_152L, stSnap.xferBytesDone)
        assertFalse(stSnap.xferCancelable)
    }

    @Test
    fun widgetShowsCompactUploadAndDownloadStatusWhenActive() {
        val ulSnap = Z1SummarySnapshot(
            reachable = true,
            connected = true,
            state = "Idle",
            pct = 0,
            job = "",
            remSec = 0,
            tcWait = false,
            tcHas = false,
            tcEtaSec = 0,
            tcTool = 0,
            xferActive = true,
            xferDir = "upload",
            xferStage = "uploading",
            xferFile = "eagle_coin.nc",
            xferPct = 42,
            xferBytesDone = 1_310_720L,
            xferBytesTotal = 3_145_728L,
            xferCancelable = true,
        )
        val ulModel = Z1WidgetProvider.computeWidgetDisplay(
            effectiveUrl = lanUrl,
            use24h = false,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            snap = ulSnap,
        )
        assertEquals("UL 42%", ulModel.stateText)
        assertEquals("eagle_coin.nc", ulModel.jobText)
        assertEquals("Uploading 42%", ulModel.line1Text)
        assertEquals("1.25 / 3.00 MB", ulModel.line2Text)

        val dlRunningSnap = Z1SummarySnapshot(
            reachable = true,
            connected = true,
            state = "Run",
            pct = 28,
            job = "coin_v3.nc",
            remSec = 600,
            tcWait = false,
            tcHas = false,
            tcEtaSec = 0,
            tcTool = 0,
            xferActive = true,
            xferDir = "download",
            xferStage = "downloading",
            xferFile = "coin_v3.nc",
            xferPct = 65,
            xferBytesDone = 681_574L,
            xferBytesTotal = 1_048_576L,
            xferCancelable = false,
        )
        val dlRunModel = Z1WidgetProvider.computeWidgetDisplay(
            effectiveUrl = lanUrl,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            snap = dlRunningSnap,
        )
        assertEquals("RUN · 28% · DL 65%", dlRunModel.stateText)
        assertEquals("coin_v3.nc", dlRunModel.jobText)
    }

    @Test
    fun parseSummaryAllowsJogFallbackInHoldAndPauseWhenSpindleStopped() {
        val holdStopped = Z1SummaryClient.parseSummary("""{"m":true,"st":"Hold","rpm":0}""", viaRemote = false)
        assertTrue(holdStopped.jogOk)
        val pauseStopped = Z1SummaryClient.parseSummary("""{"m":true,"st":"Pause","rpm":0}""", viaRemote = false)
        assertTrue(pauseStopped.jogOk)
        val holdSpinning = Z1SummaryClient.parseSummary("""{"m":true,"st":"Hold","rpm":8000}""", viaRemote = false)
        assertFalse(holdSpinning.jogOk)
    }

    @Test
    fun persistentNotificationFormatsNextToolChangeAndFinishTimes() {
        val baseMs = 1_765_000_000_000L
        val runningSnap = Z1SummarySnapshot(
            reachable = true,
            connected = true,
            state = "Run",
            pct = 42,
            job = "Eagle Coin",
            op = "Roughing",
            remSec = 3600,
            tcWait = false,
            tcHas = true,
            tcEtaSec = 754, // 12m34s
            tcTool = 2,
            tcName = "1.0mm Ball",
            tcLeft = 2,
            feedOv = 110,
            spindleOv = 100,
            fetchedAtMs = baseMs,
        )
        val model = Z1NotificationFormatter.buildModel(
            snap = runningSnap,
            cachedSnap = runningSnap,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            nowMs = baseMs + 10_000L, // 10s elapsed -> 12m24s to swap, 59m50s to finish
        )
        assertEquals(42, model.progressPct)
        assertTrue(model.isCountingDown)
        assertEquals(744, model.swapRemSec)
        assertEquals(3590, model.finishRemSec)
        assertEquals(baseMs + 10_000L + 744_000L, model.headerChronoTargetMs)
        // With default 10m threshold and 12m24s (744s) left, starts silent and schedules promotion in 144s
        assertFalse(model.promoteToActive)
        assertEquals(144, model.promoteInSec)
        assertTrue(model.title.contains("🔔 Swap "))
        assertTrue(model.title.contains("(12m)"))
        assertTrue(model.title.contains("🔕 Done "))
        assertTrue(model.title.contains("(59m)"))
        assertTrue(model.swapLabelShort.contains("🔔"))
        assertTrue(model.finishLabelShort.contains("🔕"))
        assertTrue(model.contentText.contains("Eagle Coin"))
        assertTrue(model.bigText.contains("Swap T2 (1.0mm Ball) @ "))
        assertTrue(model.bigText.contains("12m24s left"))
        assertTrue(model.bigText.contains("Finish Time: "))
        assertTrue(model.bigText.contains("59m50s left"))
        assertFalse(model.isToolSwapWaiting)

        // When within 15m threshold (12m24s <= 15m), automatically promotes to prominent channel
        val promotedModel = Z1NotificationFormatter.buildModel(
            snap = runningSnap,
            cachedSnap = runningSnap,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            nowMs = baseMs + 10_000L,
            promoteMinutes = 15,
        )
        assertTrue(promotedModel.promoteToActive)
        assertEquals(null, promotedModel.promoteInSec)

        // Always silent (0) never promotes, even when 2m left; always prominent (-1) always promotes
        val alwaysSilent = Z1NotificationFormatter.buildModel(
            snap = runningSnap.copy(tcEtaSec = 120),
            cachedSnap = runningSnap,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            nowMs = baseMs,
            promoteMinutes = 0,
        )
        assertFalse(alwaysSilent.promoteToActive)
        val alwaysProminent = Z1NotificationFormatter.buildModel(
            snap = runningSnap,
            cachedSnap = runningSnap,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            nowMs = baseMs,
            promoteMinutes = -1,
        )
        assertTrue(alwaysProminent.promoteToActive)

        val waitSnap = runningSnap.copy(state = "Tool", tcWait = true)
        val waitModel = Z1NotificationFormatter.buildModel(
            snap = waitSnap,
            cachedSnap = waitSnap,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            nowMs = baseMs,
        )
        assertTrue(waitModel.isToolSwapWaiting)
        assertTrue(waitModel.title.contains("INSERT T2 NOW"))
        assertTrue(waitModel.title.contains("Done "))
        assertTrue(!waitModel.toolSwapAlertText.isNullOrBlank())

        val finalToolSnap = runningSnap.copy(tcHas = false, tcEtaSec = 0)
        val finalModel = Z1NotificationFormatter.buildModel(
            snap = finalToolSnap,
            cachedSnap = finalToolSnap,
            use24h = true,
            durFmt = Z1Prefs.FMT_HM_COMPACT,
            nowMs = baseMs,
        )
        assertTrue(finalModel.title.contains("Done "))
        assertTrue(finalModel.title.contains("42%"))
        assertTrue(finalModel.bigText.contains("None remaining"))

        // Tool-change alarm fires only on rising edge when enabled
        assertTrue(Z1NotificationFormatter.shouldTriggerToolSwapAlarm(prevWaiting = false, nowWaiting = true, alarmEnabled = true))
        assertFalse(Z1NotificationFormatter.shouldTriggerToolSwapAlarm(prevWaiting = false, nowWaiting = true, alarmEnabled = false))
        assertFalse(Z1NotificationFormatter.shouldTriggerToolSwapAlarm(prevWaiting = true, nowWaiting = true, alarmEnabled = true))
        assertFalse(Z1NotificationFormatter.shouldTriggerToolSwapAlarm(prevWaiting = true, nowWaiting = false, alarmEnabled = true))

        // Job-finish alarm fires only on genuine Run -> Idle completion when explicitly enabled (default OFF)
        assertTrue(
            Z1NotificationFormatter.shouldTriggerJobFinishAlarm(
                prevWasRunning = true,
                prevPct = 98,
                prevRemSec = 20,
                nowConnected = true,
                nowState = "Idle",
                nowToolWait = false,
                finishAlarmEnabled = true,
            ),
        )
        assertFalse(
            Z1NotificationFormatter.shouldTriggerJobFinishAlarm(
                prevWasRunning = true,
                prevPct = 98,
                prevRemSec = 20,
                nowConnected = true,
                nowState = "Idle",
                nowToolWait = false,
                finishAlarmEnabled = false,
            ),
        )
        // Aborted mid-cut (40% done, 30m left) should not trigger job-finish alarm
        assertFalse(
            Z1NotificationFormatter.shouldTriggerJobFinishAlarm(
                prevWasRunning = true,
                prevPct = 40,
                prevRemSec = 1800,
                nowConnected = true,
                nowState = "Idle",
                nowToolWait = false,
                finishAlarmEnabled = true,
            ),
        )
        // Pausing into Hold or Tool wait should not trigger job-finish alarm
        assertFalse(
            Z1NotificationFormatter.shouldTriggerJobFinishAlarm(
                prevWasRunning = true,
                prevPct = 99,
                prevRemSec = 5,
                nowConnected = true,
                nowState = "Hold",
                nowToolWait = false,
                finishAlarmEnabled = true,
            ),
        )

        // Distinct tool-swap event signature re-triggers even if poll missed the gap between cancel & restart
        val swapKey1 = Z1NotificationFormatter.buildToolSwapKey(waitSnap)
        val revisedWaitSnap = waitSnap.copy(job = "Eagle Coin v2", tcTool = 3, tcName = "0.5mm V-Bit", pct = 18)
        val swapKey2 = Z1NotificationFormatter.buildToolSwapKey(revisedWaitSnap)
        assertFalse(
            Z1NotificationFormatter.shouldTriggerToolSwapAlarm(
                prevWaiting = true,
                nowWaiting = true,
                alarmEnabled = true,
                prevSwapKey = swapKey1,
                nowSwapKey = swapKey1,
            ),
        )
        assertTrue(
            Z1NotificationFormatter.shouldTriggerToolSwapAlarm(
                prevWaiting = true,
                nowWaiting = true,
                alarmEnabled = true,
                prevSwapKey = swapKey1,
                nowSwapKey = swapKey2,
            ),
        )

        // Fast polling during tool-change wait (10s LAN) and brief server restart recovery (15s Wi-Fi)
        assertEquals(
            10_000L,
            Z1NotificationFormatter.computeServicePollDelayMs(
                networkConnected = true,
                onWifi = true,
                snap = waitSnap,
                lastActiveSeenMs = baseMs,
                nowMs = baseMs + 5_000L,
            ),
        )
        val offlineSnap = Z1SummaryClient.offlineSnapshot(error = "Server restarting")
        assertEquals(
            15_000L,
            Z1NotificationFormatter.computeServicePollDelayMs(
                networkConnected = true,
                onWifi = true,
                snap = offlineSnap,
                lastActiveSeenMs = baseMs,
                nowMs = baseMs + 45_000L,
            ),
        )
        // After 5+ minutes offline with no active job, backs off calmly to 3 min on Wi-Fi
        assertEquals(
            180_000L,
            Z1NotificationFormatter.computeServicePollDelayMs(
                networkConnected = true,
                onWifi = true,
                snap = offlineSnap,
                lastActiveSeenMs = baseMs,
                nowMs = baseMs + 600_000L,
            ),
        )
    }

    @Test
    fun scheduledPauseUpdatesSummaryNotificationAndAlarm() {
        val baseMs = 1_765_000_000_000L
        val rawJson = """
            {
              "m": true, "st": "Run", "pct": 30, "rem": 1800,
              "job": "Medallion", "op": "Face Top",
              "tc_has": true, "tc_eta": 900, "tc_t": 2, "tc_name": "1.0mm Ball",
              "sp_has": true, "sp_eta": 240, "sp_cur": true, "sp_cur_ok": true, "sp_seg": 0, "sp_op": "Face Top",
              "ops": [
                {"i": 0, "t": 1, "name": "Face Top", "eta": 240, "done": false, "active": true, "pa": true, "pe": true},
                {"i": 1, "t": 1, "name": "Roughing", "eta": 660, "done": false, "active": false}
              ]
            }
        """.trimIndent()
        val parsed = Z1SummaryClient.parseSummary(rawJson, viaRemote = false, fetchedAtMs = baseMs)
        assertTrue(parsed.spHas)
        assertEquals(240, parsed.spEtaSec)
        assertTrue(parsed.spCur)
        assertTrue(parsed.spCurOk)
        assertFalse(parsed.spWait)
        assertEquals(0, parsed.spSeg)
        assertEquals("Face Top", parsed.spOp)
        assertEquals(2, parsed.ops.size)
        assertEquals(0, parsed.ops[0].index)
        assertTrue(parsed.ops[0].pauseAfter)
        assertTrue(parsed.ops[0].pauseEligible)

        // Upcoming scheduled pause sooner than next tool change drives countdown & promotion
        val upModel = Z1NotificationFormatter.buildModel(
            snap = parsed,
            cachedSnap = parsed,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            nowMs = baseMs + 10_000L,
            promoteMinutes = 10,
        )
        assertTrue(upModel.promoteToActive)
        assertEquals(230, upModel.swapRemSec)
        assertEquals(baseMs + 10_000L + 230_000L, upModel.headerChronoTargetMs)
        assertTrue(upModel.title.contains("⏸🔔 Pause "))
        assertTrue(upModel.bigText.contains("Pause after Face Top"))

        // Triggered scheduled pause shows Hold alert & polls every 10s on LAN
        val trigSnap = parsed.copy(state = "Hold", spHas = false, spEtaSec = 0, spCur = false, spWait = true)
        val trigModel = Z1NotificationFormatter.buildModel(
            snap = trigSnap,
            cachedSnap = trigSnap,
            use24h = true,
            durFmt = Z1Prefs.FMT_HMS_LETTERS,
            nowMs = baseMs + 250_000L,
        )
        assertTrue(trigModel.title.contains("PAUSED AFTER"))
        assertEquals("PAUSED", trigModel.swapStaticText)
        assertEquals(
            10_000L,
            Z1NotificationFormatter.computeServicePollDelayMs(
                networkConnected = true,
                onWifi = true,
                snap = trigSnap,
                lastActiveSeenMs = baseMs,
                nowMs = baseMs + 250_000L,
            ),
        )

        val key1 = Z1NotificationFormatter.buildScheduledPauseKey(trigSnap)
        assertTrue(Z1NotificationFormatter.shouldTriggerScheduledPauseAlarm(false, true, true, "", key1))
        assertFalse(Z1NotificationFormatter.shouldTriggerScheduledPauseAlarm(true, true, true, key1, key1))
        assertFalse(Z1NotificationFormatter.shouldTriggerScheduledPauseAlarm(false, true, false, "", key1))
    }

    @Test
    fun udpPushPacketParsingAndBootRestartDedup() {
        val pkt1 = """{"z1_event":1,"boot":"a1b2c3d4","seq":4,"reason":"job_loaded","state":"Run"}"""
        val parsed = Z1UdpPushListener.parseNotifyPacket(pkt1)
        assertTrue(parsed != null)
        assertEquals("a1b2c3d4", parsed!!.first)
        assertEquals(4L, parsed.second)
        assertEquals("job_loaded", parsed.third)

        // First event accepted; duplicate or older seq ignored; higher seq accepted
        assertTrue(Z1UdpPushListener.shouldAcceptEvent("", -1L, "a1b2c3d4", 4L))
        assertFalse(Z1UdpPushListener.shouldAcceptEvent("a1b2c3d4", 4L, "a1b2c3d4", 4L))
        assertFalse(Z1UdpPushListener.shouldAcceptEvent("a1b2c3d4", 4L, "a1b2c3d4", 3L))
        assertTrue(Z1UdpPushListener.shouldAcceptEvent("a1b2c3d4", 4L, "a1b2c3d4", 5L))

        // After server restart, fresh boot ID immediately accepts seq=1
        assertTrue(Z1UdpPushListener.shouldAcceptEvent("a1b2c3d4", 5L, "deadbeef", 1L))
        assertEquals(null, Z1UdpPushListener.parseNotifyPacket("""{"not_z1":true}"""))
    }

    @Test
    fun liveToolAndOperationEtaTicksDownOnlyForActiveItem() {
        assertEquals(115, Z1SummaryClient.computeLiveItemEtaSec(baseSec = 125, isActive = true, liveDeltaSec = 10))
        assertEquals(0, Z1SummaryClient.computeLiveItemEtaSec(baseSec = 5, isActive = true, liveDeltaSec = 12))
        // Upcoming (non-active) tools/ops retain their full duration until active
        assertEquals(300, Z1SummaryClient.computeLiveItemEtaSec(baseSec = 300, isActive = false, liveDeltaSec = 10))
        // Zero delta (paused/held) freezes active item ETA cleanly
        assertEquals(125, Z1SummaryClient.computeLiveItemEtaSec(baseSec = 125, isActive = true, liveDeltaSec = 0))
    }
}
