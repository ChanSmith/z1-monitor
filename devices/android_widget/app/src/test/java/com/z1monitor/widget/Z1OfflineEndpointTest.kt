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
}
