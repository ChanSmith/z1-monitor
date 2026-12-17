package com.z1monitor.widget

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.MotionEvent
import android.view.View
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import org.json.JSONObject
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs

class MainActivity : Activity() {
    private val executor = Executors.newSingleThreadExecutor()
    private val actionExecutor = Executors.newSingleThreadExecutor()
    private val jogPulseInFlight = AtomicBoolean(false)
    private val uiHandler = Handler(Looper.getMainLooper())
    private var pollingActive = false

    private var lastGoodSnap: Z1SummarySnapshot? = null
    private var lostSinceEpochMs: Long = 0L
    private var lastErrorMsg: String? = null
    private var isFetching: Boolean = false

    private var ctrlJogMode: Boolean = false
    private var ctrlStepMm: Double = 1.0
    private var abortHoldMode: Boolean = false
    private var abortArmedUntilMs: Long = 0L
    private var abortHoldStartMs: Long = 0L

    // Enclosure Camera state (always OFF by default on launch)
    private var cameraEnabled: Boolean = false
    private var cameraEnhance: Boolean = false
    private var cameraZoom2x: Boolean = false
    private var cameraController: Z1CameraStreamController? = null

    // Foreground Real-Time Push (SSE /api/monitor/events + LAN UDP :8422)
    private var sseStreamClient: Z1SseStreamClient? = null
    private var udpPushListener: Z1UdpPushListener? = null

    private val durationFormatKeys = listOf(
        Z1Prefs.FMT_HMS_LETTERS,
        Z1Prefs.FMT_COLON,
        Z1Prefs.FMT_HM_COMPACT,
    )
    private val durationFormatLabels = listOf(
        "12m34s (h/m/s — Default)",
        "12:34 (colon)",
        "12m (compact)",
    )
    private val notifPromoteValues = listOf(0, 5, 10, 15, 30, -1)
    private val notifPromoteLabels = listOf(
        "Always silent",
        "5 min before swap / finish",
        "10 min before swap / finish (Default)",
        "15 min before swap / finish",
        "30 min before swap / finish",
        "Always prominent (like Clock)",
    )

    private val pollRunnable = object : Runnable {
        override fun run() {
            if (!pollingActive) return
            refreshLiveMonitor(forcePair = false, scheduleNext = true)
        }
    }

    private val tickRunnable = object : Runnable {
        override fun run() {
            if (!pollingActive) return
            renderCurrentState()
            uiHandler.postDelayed(this, 1000L)
        }
    }

    private lateinit var tvRouteBadge: TextView
    private lateinit var btnRefreshNow: Button
    private lateinit var btnToggleSettings: Button
    private lateinit var settingsPanel: LinearLayout
    private lateinit var etUrl: EditText
    private lateinit var etRemoteUrl: EditText
    private lateinit var spDurationFmt: Spinner
    private lateinit var cb24h: CheckBox
    private lateinit var cbPersistentNotif: CheckBox
    private lateinit var cbToolAlarm: CheckBox
    private lateinit var cbFinishAlarm: CheckBox
    private lateinit var spNotifPromote: Spinner
    private lateinit var btnSave: Button
    private lateinit var btnOpenWeb: Button
    private lateinit var btnToggleKeys: Button
    private lateinit var keysPanel: LinearLayout
    private lateinit var tvKeyInfo: TextView
    private lateinit var pairedKeysList: LinearLayout

    private lateinit var cardTransfer: LinearLayout
    private lateinit var tvXferTitle: TextView
    private lateinit var tvXferPct: TextView
    private lateinit var tvXferFile: TextView
    private lateinit var tvXferBytes: TextView
    private lateinit var pbXferProgress: ProgressBar
    private lateinit var btnXferCancel: Button
    private var cancelUploadInFlight: Boolean = false

    private lateinit var cardHero: LinearLayout
    private lateinit var tvHeroState: TextView
    private lateinit var tvHeroPct: TextView
    private lateinit var tvHeroJob: TextView
    private lateinit var tvHeroOp: TextView
    private lateinit var layoutSwapBlock: LinearLayout
    private lateinit var tvFinishClock: TextView
    private lateinit var tvFinishDur: TextView
    private lateinit var tvSwapLabel: TextView
    private lateinit var tvSwapClock: TextView
    private lateinit var tvSwapDur: TextView
    private lateinit var pbJobProgress: ProgressBar
    private lateinit var tvHeroElapsed: TextView
    private lateinit var tvTelemLine1: TextView
    private lateinit var tvTelemLine2: TextView
    private lateinit var layoutToolsList: LinearLayout
    private lateinit var layoutOpsList: LinearLayout
    private var lastToolsSig: String = ""
    private val toolRowViews = mutableListOf<TextView>()
    private var lastOpsSig: String = ""
    private val opRowTextViews = mutableListOf<TextView>()

    // Enclosure Camera Views
    private lateinit var tvCamStatus: TextView
    private lateinit var btnCamToggle: Button
    private lateinit var layoutCamBody: LinearLayout
    private lateinit var btnCamEnhance: Button
    private lateinit var btnCamZoom: Button
    private lateinit var ivCamFeed: ImageView
    private lateinit var tvCamPlaceholder: TextView

    // Control & Jog Panel Views
    private lateinit var tvCtrlStatus: TextView
    private lateinit var btnCtrlTabJob: Button
    private lateinit var btnCtrlTabJog: Button
    private lateinit var btnDroX: LinearLayout
    private lateinit var btnDroY: LinearLayout
    private lateinit var btnDroZ: LinearLayout
    private lateinit var tvDroX: TextView
    private lateinit var tvDroY: TextView
    private lateinit var tvDroZ: TextView
    private lateinit var layoutCtrlJob: LinearLayout
    private lateinit var layoutCtrlJog: LinearLayout
    private lateinit var btnCtrlConfirmTool: Button
    private lateinit var btnCtrlHoldResume: Button
    private lateinit var btnCtrlAbort: Button
    private lateinit var pbAbortHold: ProgressBar
    private lateinit var btnCtrlUnlockJob: Button
    private lateinit var btnCtrlToJog: Button
    private lateinit var btnFeedDown: Button
    private lateinit var btnFeedReset: Button
    private lateinit var btnFeedUp: Button
    private lateinit var btnSpindleDown: Button
    private lateinit var btnSpindleReset: Button
    private lateinit var btnSpindleUp: Button
    private lateinit var btnAbortModeToggle: Button
    private lateinit var btnCtrlToJob: Button
    private lateinit var btnCtrlUnlockJog: Button
    private lateinit var btnCtrlQuickMove: Button
    private lateinit var btnCtrlPauseAfterOp: Button
    private lateinit var btnStep01: Button
    private lateinit var btnStep1: Button
    private lateinit var btnStep10: Button
    private lateinit var btnJogYm: Button
    private lateinit var btnJogYp: Button
    private lateinit var btnJogXm: Button
    private lateinit var btnJogXp: Button
    private lateinit var btnJogZp: Button
    private lateinit var btnJogZm: Button
    private lateinit var viewXyJoystick: XyJoystickView
    private lateinit var viewZLever: ZLeverView
    private lateinit var tvCtrlToast: TextView

    private val clearToastRunnable = Runnable {
        tvCtrlToast.visibility = View.GONE
    }

    private val clearAbortArmRunnable = Runnable {
        abortArmedUntilMs = 0L
        syncAbortButtonUi()
    }

    private val abortHoldTickRunnable = object : Runnable {
        override fun run() {
            if (abortHoldStartMs <= 0L) return
            val elapsed = System.currentTimeMillis() - abortHoldStartMs
            val pct = ((elapsed * 100L) / 1500L).toInt().coerceIn(0, 100)
            pbAbortHold.visibility = View.VISIBLE
            pbAbortHold.progress = pct
            if (elapsed >= 1500L) {
                cancelAbortGuard()
                dispatchMachineAction(JSONObject().put("action", "abort"), "Abort sent to CNC")
            } else {
                uiHandler.postDelayed(this, 30L)
            }
        }
    }

    private val quickRefreshRunnable = Runnable {
        if (pollingActive && !isFinishing && !isDestroyed) {
            refreshLiveMonitor(forcePair = false, scheduleNext = false)
        }
    }

    private val followUpRefreshRunnables = mutableListOf<Runnable>()

    private fun cancelFollowUpRefreshes() {
        uiHandler.removeCallbacks(quickRefreshRunnable)
        for (r in followUpRefreshRunnables) {
            uiHandler.removeCallbacks(r)
        }
        followUpRefreshRunnables.clear()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        @Suppress("DEPRECATION")
        window.statusBarColor = Color.parseColor("#0C0F14")
        @Suppress("DEPRECATION")
        window.navigationBarColor = Color.parseColor("#0C0F14")
        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }

        val mainScroll = findViewById<ScrollView>(R.id.main_scroll)
        val density = resources.displayMetrics.density
        val padTopExtra = (12 * density).toInt()
        val padBotExtra = (16 * density).toInt()
        ViewCompat.setOnApplyWindowInsetsListener(mainScroll) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars())
            v.setPadding(bars.left, bars.top + padTopExtra, bars.right, bars.bottom + padBotExtra)
            insets
        }
        ViewCompat.requestApplyInsets(mainScroll)

        tvRouteBadge = findViewById(R.id.tv_route_badge)
        btnRefreshNow = findViewById(R.id.btn_refresh_now)
        btnToggleSettings = findViewById(R.id.btn_toggle_settings)
        btnRefreshNow.setOnClickListener {
            uiHandler.removeCallbacks(pollRunnable)
            refreshLiveMonitor(forcePair = false, scheduleNext = true, forceLanProbe = true)
            sseStreamClient?.reconnectNow()
        }
        settingsPanel = findViewById(R.id.layout_settings_panel)
        etUrl = findViewById(R.id.et_server_url)
        etRemoteUrl = findViewById(R.id.et_remote_url)
        spDurationFmt = findViewById(R.id.sp_duration_format)
        cb24h = findViewById(R.id.cb_use_24h)
        cbPersistentNotif = findViewById(R.id.cb_persistent_notif)
        cbToolAlarm = findViewById(R.id.cb_tool_alarm)
        cbFinishAlarm = findViewById(R.id.cb_finish_alarm)
        spNotifPromote = findViewById(R.id.sp_notif_promote)
        btnSave = findViewById(R.id.btn_save_refresh)
        btnOpenWeb = findViewById(R.id.btn_open_web)
        btnToggleKeys = findViewById(R.id.btn_toggle_keys)
        keysPanel = findViewById(R.id.layout_keys_panel)
        tvKeyInfo = findViewById(R.id.tv_key_info)
        pairedKeysList = findViewById(R.id.layout_paired_keys)

        cardTransfer = findViewById(R.id.card_transfer)
        tvXferTitle = findViewById(R.id.tv_xfer_title)
        tvXferPct = findViewById(R.id.tv_xfer_pct)
        tvXferFile = findViewById(R.id.tv_xfer_file)
        tvXferBytes = findViewById(R.id.tv_xfer_bytes)
        pbXferProgress = findViewById(R.id.pb_xfer_progress)
        btnXferCancel = findViewById(R.id.btn_xfer_cancel)
        btnXferCancel.setOnClickListener {
            if (cancelUploadInFlight) return@setOnClickListener
            cancelUploadInFlight = true
            btnXferCancel.isEnabled = false
            btnXferCancel.text = "Cancelling…"
            val appCtx = applicationContext
            actionExecutor.execute {
                val res = Z1SummaryClient.cancelActiveUpload(appCtx)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    cancelUploadInFlight = false
                    btnXferCancel.isEnabled = true
                    btnXferCancel.text = "✕ Cancel Upload"
                    if (res.ok) {
                        showControlToast("Upload cancellation requested", isError = false)
                        scheduleQuickRefresh(350L)
                    } else {
                        showControlToast(res.message, isError = true)
                    }
                }
            }
        }

        cardHero = findViewById(R.id.card_hero)
        tvHeroState = findViewById(R.id.tv_hero_state)
        tvHeroPct = findViewById(R.id.tv_hero_pct)
        tvHeroJob = findViewById(R.id.tv_hero_job)
        tvHeroOp = findViewById(R.id.tv_hero_op)
        layoutSwapBlock = findViewById(R.id.layout_swap_block)
        tvFinishClock = findViewById(R.id.tv_finish_clock)
        tvFinishDur = findViewById(R.id.tv_finish_dur)
        tvSwapLabel = findViewById(R.id.tv_swap_label)
        tvSwapClock = findViewById(R.id.tv_swap_clock)
        tvSwapDur = findViewById(R.id.tv_swap_dur)
        pbJobProgress = findViewById(R.id.pb_job_progress)
        tvHeroElapsed = findViewById(R.id.tv_hero_elapsed)
        tvTelemLine1 = findViewById(R.id.tv_telem_line1)
        tvTelemLine2 = findViewById(R.id.tv_telem_line2)
        layoutToolsList = findViewById(R.id.layout_tools_list)
        layoutOpsList = findViewById(R.id.layout_ops_list)

        tvCamStatus = findViewById(R.id.tv_cam_status)
        btnCamToggle = findViewById(R.id.btn_cam_toggle)
        layoutCamBody = findViewById(R.id.layout_cam_body)
        btnCamEnhance = findViewById(R.id.btn_cam_enhance)
        btnCamZoom = findViewById(R.id.btn_cam_zoom)
        ivCamFeed = findViewById(R.id.iv_cam_feed)
        tvCamPlaceholder = findViewById(R.id.tv_cam_placeholder)

        cameraEnabled = false
        cameraEnhance = Z1Prefs.isCameraEnhance(this)
        cameraZoom2x = Z1Prefs.isCameraZoom2x(this)
        cameraController = Z1CameraStreamController(
            appContext = applicationContext,
            onStateChanged = { state, detail ->
                if (!isFinishing && !isDestroyed) {
                    renderCameraState(state, detail)
                }
            },
            onFrameDecoded = { bmp ->
                if (!isFinishing && !isDestroyed && cameraEnabled) {
                    ivCamFeed.setImageBitmap(bmp)
                    tvCamPlaceholder.visibility = View.GONE
                }
            },
        )
        wireCameraPanelListeners()

        tvCtrlStatus = findViewById(R.id.tv_ctrl_status)
        btnCtrlTabJob = findViewById(R.id.btn_ctrl_tab_job)
        btnCtrlTabJog = findViewById(R.id.btn_ctrl_tab_jog)
        btnDroX = findViewById(R.id.btn_dro_x)
        btnDroY = findViewById(R.id.btn_dro_y)
        btnDroZ = findViewById(R.id.btn_dro_z)
        tvDroX = findViewById(R.id.tv_dro_x)
        tvDroY = findViewById(R.id.tv_dro_y)
        tvDroZ = findViewById(R.id.tv_dro_z)
        layoutCtrlJob = findViewById(R.id.layout_ctrl_job)
        layoutCtrlJog = findViewById(R.id.layout_ctrl_jog)
        btnCtrlConfirmTool = findViewById(R.id.btn_ctrl_confirm_tool)
        btnCtrlHoldResume = findViewById(R.id.btn_ctrl_hold_resume)
        btnCtrlAbort = findViewById(R.id.btn_ctrl_abort)
        pbAbortHold = findViewById(R.id.pb_abort_hold)
        btnCtrlUnlockJob = findViewById(R.id.btn_ctrl_unlock_job)
        btnCtrlToJog = findViewById(R.id.btn_ctrl_to_jog)
        btnFeedDown = findViewById(R.id.btn_feed_down)
        btnFeedReset = findViewById(R.id.btn_feed_reset)
        btnFeedUp = findViewById(R.id.btn_feed_up)
        btnSpindleDown = findViewById(R.id.btn_spindle_down)
        btnSpindleReset = findViewById(R.id.btn_spindle_reset)
        btnSpindleUp = findViewById(R.id.btn_spindle_up)
        btnAbortModeToggle = findViewById(R.id.btn_abort_mode_toggle)
        btnCtrlToJob = findViewById(R.id.btn_ctrl_to_job)
        btnCtrlUnlockJog = findViewById(R.id.btn_ctrl_unlock_jog)
        btnCtrlQuickMove = findViewById(R.id.btn_ctrl_quick_move)
        btnCtrlPauseAfterOp = findViewById(R.id.btn_ctrl_pause_after_op)
        btnStep01 = findViewById(R.id.btn_step_01)
        btnStep1 = findViewById(R.id.btn_step_1)
        btnStep10 = findViewById(R.id.btn_step_10)
        btnJogYm = findViewById(R.id.btn_jog_ym)
        btnJogYp = findViewById(R.id.btn_jog_yp)
        btnJogXm = findViewById(R.id.btn_jog_xm)
        btnJogXp = findViewById(R.id.btn_jog_xp)
        btnJogZp = findViewById(R.id.btn_jog_zp)
        btnJogZm = findViewById(R.id.btn_jog_zm)
        viewXyJoystick = findViewById(R.id.view_xy_joystick)
        viewZLever = findViewById(R.id.view_z_lever)
        tvCtrlToast = findViewById(R.id.tv_ctrl_toast)

        abortHoldMode = Z1Prefs.isAbortHoldMode(this)
        wireControlPanelListeners()

        val fmtAdapter = ArrayAdapter(
            this,
            R.layout.spinner_item,
            durationFormatLabels,
        ).apply {
            setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
        }
        spDurationFmt.adapter = fmtAdapter

        val promoteAdapter = ArrayAdapter(
            this,
            R.layout.spinner_item,
            notifPromoteLabels,
        ).apply {
            setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
        }
        spNotifPromote.adapter = promoteAdapter

        val savedLan = Z1Prefs.getServerUrl(this)
        val savedDurFmt = Z1Prefs.getDurationFormat(this)
        val savedPromote = Z1Prefs.getNotifPromoteMinutes(this)
        etUrl.setText(savedLan)
        etRemoteUrl.setText(Z1Prefs.getRemoteUrl(this))
        cb24h.isChecked = Z1Prefs.isUse24h(this)
        cbPersistentNotif.isChecked = Z1Prefs.isPersistentNotifEnabled(this)
        cbToolAlarm.isChecked = Z1Prefs.isToolChangeAlarmEnabled(this)
        cbFinishAlarm.isChecked = Z1Prefs.isJobFinishAlarmEnabled(this)
        spDurationFmt.setSelection(durationFormatKeys.indexOf(savedDurFmt).coerceAtLeast(0))
        spNotifPromote.setSelection(notifPromoteValues.indexOf(savedPromote).let { if (it >= 0) it else 2 })

        Z1MonitorNotificationService.ensureChannels(this)
        cbPersistentNotif.setOnCheckedChangeListener { _, isChecked ->
            Z1Prefs.setPersistentNotifEnabled(this, isChecked)
            if (isChecked) {
                ensurePersistentNotificationRunning(requestPermissionIfNeeded = true)
            } else {
                Z1MonitorNotificationService.stop(this)
            }
        }
        cbToolAlarm.setOnCheckedChangeListener { _, isChecked ->
            Z1Prefs.setToolChangeAlarmEnabled(this, isChecked)
            if (!isChecked) {
                Z1MonitorNotificationService.silenceAlarm(this)
            }
            Z1MonitorNotificationService.syncFromApp(this)
        }
        cbFinishAlarm.setOnCheckedChangeListener { _, isChecked ->
            Z1Prefs.setJobFinishAlarmEnabled(this, isChecked)
            if (!isChecked) {
                Z1MonitorNotificationService.silenceAlarm(this)
            }
            Z1MonitorNotificationService.syncFromApp(this)
        }
        spNotifPromote.onItemSelectedListener = object : android.widget.AdapterView.OnItemSelectedListener {
            override fun onItemSelected(
                parent: android.widget.AdapterView<*>?,
                view: View?,
                position: Int,
                id: Long,
            ) {
                val mins = notifPromoteValues.getOrElse(position) { 10 }
                if (Z1Prefs.getNotifPromoteMinutes(this@MainActivity) != mins) {
                    Z1Prefs.setNotifPromoteMinutes(this@MainActivity, mins)
                    Z1MonitorNotificationService.syncFromApp(this@MainActivity)
                }
            }
            override fun onNothingSelected(parent: android.widget.AdapterView<*>?) {}
        }
        if (Z1Prefs.isPersistentNotifEnabled(this)) {
            ensurePersistentNotificationRunning(requestPermissionIfNeeded = true)
        }

        if (savedLan == Z1Prefs.DEFAULT_SERVER_URL && Z1Prefs.getPinnedFingerprint(this).isEmpty()) {
            settingsPanel.visibility = View.VISIBLE
        }

        hydrateFromSharedCache()
        renderCurrentState()

        btnToggleSettings.setOnClickListener {
            val isHidden = settingsPanel.visibility == View.GONE
            settingsPanel.visibility = if (isHidden) View.VISIBLE else View.GONE
        }

        btnToggleKeys.setOnClickListener {
            val isHidden = keysPanel.visibility == View.GONE
            keysPanel.visibility = if (isHidden) View.VISIBLE else View.GONE
            if (isHidden) {
                refreshKeyManagementUi()
            }
        }

        btnSave.setOnClickListener {
            val normLan = Z1Prefs.normalizeServerUrl(etUrl.text?.toString(), "http")
                .ifEmpty { Z1Prefs.DEFAULT_SERVER_URL }
            val normRemote = Z1Prefs.normalizeServerUrl(etRemoteUrl.text?.toString(), "https")
            val use24h = cb24h.isChecked
            val selFmt = durationFormatKeys.getOrElse(spDurationFmt.selectedItemPosition) {
                Z1Prefs.FMT_HMS_LETTERS
            }
            etUrl.setText(normLan)
            etRemoteUrl.setText(normRemote)
            Z1Prefs.saveSettings(this, normLan, normRemote, use24h, selFmt)
            if (Z1Prefs.isPersistentNotifEnabled(this)) {
                ensurePersistentNotificationRunning(requestPermissionIfNeeded = false)
            }
            refreshLiveMonitor(forcePair = true, scheduleNext = true)
        }

        btnOpenWeb.setOnClickListener {
            val normLan = Z1Prefs.normalizeServerUrl(etUrl.text?.toString(), "http")
                .ifEmpty { Z1Prefs.DEFAULT_SERVER_URL }
            val normRemote = Z1Prefs.normalizeServerUrl(etRemoteUrl.text?.toString(), "https")
            val selFmt = durationFormatKeys.getOrElse(spDurationFmt.selectedItemPosition) {
                Z1Prefs.FMT_HMS_LETTERS
            }
            Z1Prefs.saveSettings(this, normLan, normRemote, cb24h.isChecked, selFmt)
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("$normLan/monitor")))
        }
    }

    override fun onResume() {
        super.onResume()
        cbPersistentNotif.isChecked = Z1Prefs.isPersistentNotifEnabled(this)
        cbToolAlarm.isChecked = Z1Prefs.isToolChangeAlarmEnabled(this)
        cbFinishAlarm.isChecked = Z1Prefs.isJobFinishAlarmEnabled(this)
        if (Z1Prefs.isPersistentNotifEnabled(this) &&
            Z1MonitorNotificationService.hasNotificationPermission(this)
        ) {
            Z1MonitorNotificationService.silenceAlarm(this)
            Z1MonitorNotificationService.start(this)
        }
        hydrateFromSharedCache()
        pollingActive = true
        uiHandler.removeCallbacks(pollRunnable)
        uiHandler.removeCallbacks(tickRunnable)
        uiHandler.post(pollRunnable)
        uiHandler.post(tickRunnable)
        startLivePushClients()
        if (cameraEnabled) {
            cameraController?.start(cameraEnhance, cameraZoom2x)
        }
    }

    override fun onPause() {
        super.onPause()
        pollingActive = false
        uiHandler.removeCallbacks(pollRunnable)
        uiHandler.removeCallbacks(tickRunnable)
        cancelFollowUpRefreshes()
        cancelAbortGuard()
        stopLivePushClients()
        cameraController?.stop(emitOffState = false)
    }

    override fun onStop() {
        super.onStop()
        cameraController?.stop(emitOffState = false)
        Z1WidgetProvider.syncWidgetsFromCache(applicationContext)
    }

    override fun onDestroy() {
        stopLivePushClients()
        cameraController?.shutdown()
        cameraController = null
        super.onDestroy()
    }

    private fun startLivePushClients() {
        if (sseStreamClient == null) {
            val appCtx = applicationContext
            sseStreamClient = Z1SseStreamClient(appCtx) { snap ->
                Z1WidgetProvider.syncWidgetsFromApp(appCtx, snap)
                Z1MonitorNotificationService.syncFromApp(appCtx, snap)
                runOnUiThread {
                    if (isFinishing || isDestroyed) return@runOnUiThread
                    lastGoodSnap = snap
                    lostSinceEpochMs = 0L
                    lastErrorMsg = null
                    isFetching = false
                    renderCurrentState()
                }
            }
        }
        sseStreamClient?.start()

        if (udpPushListener == null) {
            udpPushListener = Z1UdpPushListener { _, _, _ ->
                runOnUiThread {
                    if (!pollingActive || isFinishing || isDestroyed) return@runOnUiThread
                    sseStreamClient?.reconnectNow()
                    scheduleQuickRefresh(120L)
                }
            }
        }
        udpPushListener?.start()
    }

    private fun stopLivePushClients() {
        sseStreamClient?.stop()
        udpPushListener?.stop()
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_POST_NOTIFICATIONS) {
            val granted = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            if (granted && Z1Prefs.isPersistentNotifEnabled(this)) {
                Z1MonitorNotificationService.start(this)
            } else if (!granted) {
                Z1Prefs.setPersistentNotifEnabled(this, false)
                cbPersistentNotif.isChecked = false
            }
        }
    }

    private fun ensurePersistentNotificationRunning(requestPermissionIfNeeded: Boolean) {
        if (!Z1Prefs.isPersistentNotifEnabled(this)) return
        if (Z1MonitorNotificationService.hasNotificationPermission(this)) {
            Z1MonitorNotificationService.start(this)
        } else if (requestPermissionIfNeeded && Build.VERSION.SDK_INT >= 33) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQ_POST_NOTIFICATIONS)
        }
    }

    private fun hydrateFromSharedCache() {
        val cached = Z1Prefs.getCachedSnapshot(this)
        val cur = lastGoodSnap
        if (cached != null && (cur == null || cached.fetchedAtMs >= cur.fetchedAtMs)) {
            lastGoodSnap = cached
        }
        if (Z1Prefs.wasLastFetchSuccess(this)) {
            lostSinceEpochMs = 0L
            lastErrorMsg = null
        } else {
            lostSinceEpochMs = Z1Prefs.getLastLostSinceMs(this)
            lastErrorMsg = Z1Prefs.getLastFetchError(this).ifEmpty { null }
        }
    }

    private fun computeAdaptivePollDelayMs(): Long {
        if (!Z1SummaryClient.isNetworkConnected(this)) {
            return 3600_000L // hourly
        }
        val onWifi = Z1SummaryClient.isOnWifi(this)
        val snap = lastGoodSnap
        val stLow = snap?.state?.lowercase(Locale.US).orEmpty()
        val isToolWait = snap != null && snap.connected && (snap.tcWait || stLow == "tool")
        val isPaused = snap != null && snap.connected && !isToolWait &&
            stLow in setOf("hold", "pause", "door", "wait")
        val isRunning = snap != null && snap.connected && stLow == "run" && !isToolWait
        val isLocal = (snap == null || !snap.viaRemote) && onWifi

        if (snap != null && snap.xferActive) {
            return if (isLocal) 1_500L else 3_000L
        }

        // Fast recovery during brief server restarts (first 5 minutes after losing connection)
        val recentlyLost = lostSinceEpochMs > 0L &&
            (System.currentTimeMillis() - lostSinceEpochMs) < 300_000L
        if (recentlyLost) {
            return if (onWifi) 15_000L else 30_000L
        }

        return when {
            isLocal && (isToolWait || isPaused) -> 10_000L // 10s so tool-change / resume clears promptly
            isLocal && isRunning -> 30_000L // 30s during active cut on LAN
            isLocal -> 300_000L // 5 min when idle on LAN
            onWifi && (isToolWait || isPaused) -> 20_000L
            onWifi && isRunning -> 60_000L
            onWifi -> 600_000L
            isToolWait || isPaused -> 30_000L
            isRunning -> 120_000L
            else -> 1800_000L
        }
    }

    companion object {
        private const val REQ_POST_NOTIFICATIONS = 4109
    }

    private fun refreshLiveMonitor(
        forcePair: Boolean,
        scheduleNext: Boolean = false,
        forceLanProbe: Boolean = false,
    ) {
        val appCtx = applicationContext
        val lanUrl = Z1Prefs.getServerUrl(appCtx)
        isFetching = true
        syncRefreshButtonUi()
        renderCurrentState()

        executor.execute {
            val canReachLanForPair = Z1SummaryClient.isOnWifi(appCtx) ||
                Z1SummaryClient.hasVpnTransport(appCtx) ||
                !Z1SummaryClient.isPrivateLanUrl(lanUrl)
            if (forcePair && canReachLanForPair) {
                Z1SummaryClient.pairOverLan(appCtx, lanUrl)
            }
            val snap = Z1SummaryClient.fetchSummary(
                appCtx,
                preferLanProbe = (forcePair || forceLanProbe) && canReachLanForPair,
            )
            Z1WidgetProvider.syncWidgetsFromApp(appCtx, snap)
            Z1MonitorNotificationService.syncFromApp(appCtx, snap)

            val autoRemote = Z1Prefs.getRemoteUrl(appCtx)
            val nowMs = System.currentTimeMillis()

            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                isFetching = false
                syncRefreshButtonUi()
                if (etRemoteUrl.text.isNullOrBlank() && autoRemote.isNotEmpty()) {
                    etRemoteUrl.setText(autoRemote)
                }
                if (snap.reachable) {
                    lastGoodSnap = snap
                    lostSinceEpochMs = 0L
                    lastErrorMsg = null
                } else {
                    if (lastGoodSnap == null) {
                        lastGoodSnap = Z1Prefs.getCachedSnapshot(appCtx)
                    }
                    if (lostSinceEpochMs == 0L) {
                        lostSinceEpochMs = Z1Prefs.getLastLostSinceMs(appCtx)
                            .takeIf { it > 0L } ?: nowMs
                    }
                    lastErrorMsg = snap.error
                }
                renderCurrentState()
                if (forcePair && keysPanel.visibility == View.VISIBLE) {
                    refreshKeyManagementUi()
                }
                if (scheduleNext && pollingActive) {
                    uiHandler.removeCallbacks(pollRunnable)
                    uiHandler.postDelayed(pollRunnable, computeAdaptivePollDelayMs())
                }
            }
        }
    }

    private fun syncRefreshButtonUi() {
        if (!::btnRefreshNow.isInitialized) return
        btnRefreshNow.text = if (isFetching) "…" else "↻"
        btnRefreshNow.alpha = if (isFetching) 0.55f else 1.0f
    }

    private fun renderCurrentState() {
        syncRefreshButtonUi()
        val use24h = Z1Prefs.isUse24h(this)
        val durFmt = Z1Prefs.getDurationFormat(this)
        val snap = lastGoodSnap
        if (snap == null) {
            renderOfflineUi(durFmt)
            return
        }

        val nowMs = System.currentTimeMillis()
        val isLost = lostSinceEpochMs > 0L || !Z1SummaryClient.isNetworkConnected(this)
        val ageMs = if (snap.fetchedAtMs > 0L) (nowMs - snap.fetchedAtMs).coerceAtLeast(0L) else 0L
        val ageSec = (ageMs / 1000L).toInt()

        val stLow = snap.state.lowercase(Locale.US)
        val isRunning = snap.connected && stLow == "run" && !snap.tcWait
        val rawDeltaSec = if (isRunning) ageSec else 0
        val boundedDeltaSec = if (isLost && snap.remSec > 0) {
            rawDeltaSec.coerceAtMost(snap.remSec)
        } else {
            rawDeltaSec
        }

        val interpRem = (snap.remSec - rawDeltaSec).coerceAtLeast(0)
        val interpTcEta = if (snap.tcHas) (snap.tcEtaSec - rawDeltaSec).coerceAtLeast(0) else 0
        val interpSpEta = if (snap.spHas) (snap.spEtaSec - rawDeltaSec).coerceAtLeast(0) else 0
        val interpElap = if (isRunning) snap.elapSec + boundedDeltaSec else snap.elapSec

        // Connection-loss grace: 2 min on LAN, 5 min off local network
        val effectiveLostOrigin = when {
            lostSinceEpochMs > 0L -> lostSinceEpochMs
            isLost && snap.fetchedAtMs > 0L -> snap.fetchedAtMs
            else -> 0L
        }
        val lostMs = if (effectiveLostOrigin > 0L) {
            (nowMs - effectiveLostOrigin).coerceAtLeast(0L)
        } else {
            0L
        }
        val graceMs = if (snap.viaRemote) 300_000L else 120_000L

        renderMonitorUi(
            snap = snap,
            use24h = use24h,
            durFmt = durFmt,
            remSec = interpRem,
            tcEtaSec = interpTcEta,
            spEtaSec = interpSpEta,
            liveDeltaSec = rawDeltaSec,
            elapSec = interpElap,
            isLost = isLost,
            showStaleWarning = isLost && lostMs >= graceMs,
            lostSec = (lostMs / 1000L).toInt(),
            ageSec = ageSec,
        )
    }

    private fun renderOfflineUi(durFmt: String) {
        val red = Color.parseColor("#EF4444")
        val muted = Color.parseColor("#94A3B8")
        val effectiveRemote = Z1Prefs.isEffectiveRemote(this, fallbackViaRemote = false)
        val effectiveUrl = Z1Prefs.getEffectiveEndpointUrl(this, fallbackViaRemote = effectiveRemote)
        val endpointShort = Z1SummaryClient.stripUrlScheme(effectiveUrl)

        if (isFetching) {
            tvRouteBadge.text = "Connecting to $endpointShort…"
            tvRouteBadge.setTextColor(muted)
            cardHero.setBackgroundResource(R.drawable.card_bg)
            tvHeroState.text = "CONNECTING"
            tvHeroState.setTextColor(muted)
            tvHeroPct.text = "--"
            tvHeroJob.text = "Makera Z1 CNC"
            tvHeroOp.text = "Reaching $endpointShort…"
            tvFinishClock.text = "…"
            tvFinishClock.setTextColor(muted)
            tvFinishDur.text = endpointShort
        } else {
            tvRouteBadge.text = "Offline · $endpointShort"
            tvRouteBadge.setTextColor(red)
            cardHero.setBackgroundResource(R.drawable.card_bg)
            tvHeroState.text = "OFFLINE"
            tvHeroState.setTextColor(muted)
            tvHeroPct.text = "--"
            tvHeroJob.text = "Server Unreachable"
            tvHeroOp.text = if (effectiveRemote) {
                "Remote ($endpointShort) unreachable."
            } else {
                "Tap ⚙ Setup to configure or pair on Wi-Fi."
            }
            tvFinishClock.text = "Offline"
            tvFinishClock.setTextColor(muted)
            tvFinishDur.text = lastErrorMsg ?: endpointShort
        }
        cardTransfer.visibility = View.GONE
        layoutSwapBlock.visibility = View.GONE
        pbJobProgress.progress = 0
        tvHeroElapsed.text = "Elapsed ${Z1SummaryClient.formatDuration(0, durFmt)}"
        renderControlCard(null)
    }

    private fun renderMonitorUi(
        snap: Z1SummarySnapshot,
        use24h: Boolean,
        durFmt: String,
        remSec: Int,
        tcEtaSec: Int,
        spEtaSec: Int,
        liveDeltaSec: Int,
        elapSec: Int,
        isLost: Boolean,
        showStaleWarning: Boolean,
        lostSec: Int,
        ageSec: Int,
    ) {
        val amber = Color.parseColor("#F59E0B")
        val green = Color.parseColor("#10B981")
        val red = Color.parseColor("#EF4444")
        val muted = Color.parseColor("#94A3B8")
        val light = Color.parseColor("#E2E8F0")

        val snapRouteLabel = if (snap.viaRemote) "Remote Pinned-TLS" else "Local LAN"
        val effectiveRemote = Z1Prefs.isEffectiveRemote(this, fallbackViaRemote = snap.viaRemote)
        val targetRouteLabel = if (effectiveRemote) "Remote Pinned-TLS" else "Local LAN"
        val effectiveUrl = Z1Prefs.getEffectiveEndpointUrl(this, fallbackViaRemote = effectiveRemote)
        val endpointShort = Z1SummaryClient.stripUrlScheme(effectiveUrl)
        val ageFmt = Z1SummaryClient.formatCompactAge(ageSec)

        when {
            isFetching && isLost -> {
                tvRouteBadge.text = "Reconnecting ($targetRouteLabel)… · Cached $ageFmt ago"
                tvRouteBadge.setTextColor(amber)
            }
            isFetching && ageSec >= 15 -> {
                tvRouteBadge.text = "$targetRouteLabel · Refreshing… (cached $ageFmt ago)"
                tvRouteBadge.setTextColor(muted)
            }
            showStaleWarning -> {
                val lostFmt = Z1SummaryClient.formatDuration(lostSec.coerceAtLeast(ageSec), durFmt)
                tvRouteBadge.text = "Connection lost ($lostFmt ago) · $endpointShort"
                tvRouteBadge.setTextColor(amber)
            }
            isLost -> {
                val timerSuffix = if (snap.connected &&
                    snap.state.equals("run", ignoreCase = true) &&
                    !snap.tcWait &&
                    remSec > 0
                ) {
                    " · Local timer"
                } else {
                    ""
                }
                tvRouteBadge.text = "Offline ($endpointShort) · Cached $ageFmt ago$timerSuffix"
                tvRouteBadge.setTextColor(amber)
            }
            else -> {
                val statusPart = if (snap.connected) "CNC Connected" else "CNC Disconnected"
                val agePart = if (ageSec >= 90) " ($ageFmt ago)" else ""
                tvRouteBadge.text = "$snapRouteLabel · $statusPart$agePart"
                tvRouteBadge.setTextColor(if (snap.connected) green else amber)
            }
        }

        val stLow = snap.state.lowercase(Locale.US)
        val isToolWait = snap.tcWait || stLow == "tool"
        val sky = Color.parseColor("#38BDF8")

        if (snap.xferActive && !isLost) {
            cardTransfer.visibility = View.VISIBLE
            val stageLow = snap.xferStage.lowercase(Locale.US)
            val isUpload = snap.xferDir == "upload"
            val (titleText, accentColor) = when {
                stageLow == "checking_md5" -> "CHECKING MD5 ON Z1 SD" to amber
                stageLow == "starting" -> "STARTING JOB ON Z1" to green
                isUpload || stageLow == "uploading" -> "UPLOADING TO Z1 SD" to amber
                else -> "DOWNLOADING FROM Z1 SD" to sky
            }
            tvXferTitle.text = titleText
            tvXferTitle.setTextColor(accentColor)
            tvXferPct.text = "${snap.xferPct}%"
            tvXferFile.text = snap.xferFile.ifBlank { "SD Card Transfer" }
            tvXferBytes.text = Z1SummaryClient.formatTransferBytes(snap.xferBytesDone, snap.xferBytesTotal)
            pbXferProgress.progress = snap.xferPct.coerceIn(0, 100)
            pbXferProgress.progressTintList = ColorStateList.valueOf(accentColor)
            val showCancel = isUpload && snap.xferCancelable
            btnXferCancel.visibility = if (showCancel) View.VISIBLE else View.GONE
            if (!showCancel && !cancelUploadInFlight) {
                btnXferCancel.isEnabled = true
                btnXferCancel.text = "✕ Cancel Upload"
            }
        } else {
            cardTransfer.visibility = View.GONE
        }

        cardHero.setBackgroundResource(
            if (isToolWait) R.drawable.card_alert_bg else R.drawable.card_bg,
        )
        tvHeroState.text = if (isToolWait) "TOOL SWAP REQUIRED" else snap.state.uppercase(Locale.US)
        tvHeroState.setTextColor(
            when {
                isToolWait -> red
                stLow == "run" -> green
                else -> amber
            },
        )
        tvHeroPct.text = "${snap.pct}%"
        pbJobProgress.progress = snap.pct
        tvHeroJob.text = snap.job.ifBlank { "Makera Z1 CNC" }
        tvHeroOp.text = snap.op

        // Completion block (equal weight with tool swap)
        if (!snap.connected) {
            tvFinishClock.text = "Disconnected"
            tvFinishClock.setTextColor(muted)
            tvFinishDur.text = "Connect in Web UI"
        } else if (remSec > 0) {
            tvFinishClock.text = Z1SummaryClient.formatWallClockOffset(remSec, use24h)
            tvFinishClock.setTextColor(if (isLost) amber else green)
            val prefix = if (isLost) "~" else ""
            tvFinishDur.text = "$prefix${Z1SummaryClient.formatDuration(remSec, durFmt)} left"
        } else if (isLost && snap.remSec > 0) {
            tvFinishClock.text = "Est. Done"
            tvFinishClock.setTextColor(amber)
            tvFinishDur.text = "Cached $ageFmt ago (offline)"
        } else {
            tvFinishClock.text = "Idle"
            tvFinishClock.setTextColor(light)
            tvFinishDur.text = "Ready"
        }

        // Tool swap / Scheduled pause block: shown when a tool swap or scheduled pause is waiting or upcoming
        val spSooner = snap.spHas && (spEtaSec > 0 || !isLost) && (!snap.tcHas || spEtaSec <= tcEtaSec)
        if (snap.connected && isToolWait) {
            layoutSwapBlock.visibility = View.VISIBLE
            val tLbl = if (snap.tcTool > 0) "T${snap.tcTool}" else "Tool"
            tvSwapLabel.text = "TOOL SWAP NOW"
            tvSwapClock.text = "INSERT $tLbl"
            tvSwapClock.setTextColor(red)
            tvSwapDur.text = snap.tcName.ifBlank { "Paused for tool swap" }
        } else if (snap.connected && snap.spWait) {
            layoutSwapBlock.visibility = View.VISIBLE
            tvSwapLabel.text = "PAUSED AFTER OP"
            tvSwapClock.text = "AUTO HOLD"
            tvSwapClock.setTextColor(amber)
            val opLbl = snap.spOp.ifBlank { snap.op.ifBlank { "Operation complete" } }
            tvSwapDur.text = "Completed $opLbl · Resume or Abort"
        } else if (snap.connected && spSooner) {
            layoutSwapBlock.visibility = View.VISIBLE
            tvSwapLabel.text = "SCHEDULED PAUSE"
            tvSwapClock.text = Z1SummaryClient.formatWallClockOffset(spEtaSec, use24h)
            tvSwapClock.setTextColor(amber)
            val etaStr = Z1SummaryClient.formatDuration(spEtaSec, durFmt)
            val opPart = if (snap.spOp.isNotBlank()) " · After ${snap.spOp}" else ""
            val prefix = if (isLost) "~" else ""
            tvSwapDur.text = "$prefix${etaStr} left$opPart"
        } else if (snap.connected && snap.tcHas && (tcEtaSec > 0 || !isLost)) {
            layoutSwapBlock.visibility = View.VISIBLE
            val tLbl = if (snap.tcTool > 0) "T${snap.tcTool}" else "Tool"
            val remSwaps = if (snap.tcLeft > 1) " · ${snap.tcLeft} left" else ""
            tvSwapLabel.text = "SWAP $tLbl$remSwaps"
            tvSwapClock.text = Z1SummaryClient.formatWallClockOffset(tcEtaSec, use24h)
            tvSwapClock.setTextColor(amber)
            val etaStr = Z1SummaryClient.formatDuration(tcEtaSec, durFmt)
            val namePart = if (snap.tcName.isNotBlank()) " · ${snap.tcName}" else ""
            val prefix = if (isLost) "~" else ""
            tvSwapDur.text = "$prefix${etaStr} left$namePart"
        } else {
            layoutSwapBlock.visibility = View.GONE
        }

        // Less weight on elapsed; no duplicate of remaining/completion
        tvHeroElapsed.text = "Elapsed ${Z1SummaryClient.formatDuration(elapSec, durFmt)}"

        // Machine Control & Jog Card
        renderControlCard(snap)

        // Live Telemetry (actual mm/min & RPM; overrides are shown in the Control Card)
        tvTelemLine1.text = "Feed: ${snap.feedMmMin} mm/min  |  Spindle: ${snap.rpm} RPM"
        val toolStr = if (snap.activeTool > 0) {
            val tBase = "T${snap.activeTool}/${snap.toolCount.coerceAtLeast(snap.activeTool)}"
            if (snap.activeToolName.isNotBlank()) "$tBase (${snap.activeToolName})" else tBase
        } else {
            "--"
        }
        tvTelemLine2.text = String.format(
            Locale.US,
            "Tool: %s\nWPos: X%+.2f  Y%+.2f  Z%+.2f",
            toolStr,
            snap.wx,
            snap.wy,
            snap.wz,
        )

        // Ordered Tool Sheet (live 1 Hz countdown on active tool; reuse views to avoid flicker)
        val toolsSig = if (snap.tools.isEmpty()) {
            "empty"
        } else {
            snap.tools.joinToString("|") { "${it.toolLabel}:${it.name}:${it.statusCode}" }
        }
        val toolLabels = snap.tools.map { tool ->
            val (badge, col) = when (tool.statusCode) {
                2 -> "[DONE]" to muted
                1 -> "[NOW]" to green
                else -> "[NEXT]" to amber
            }
            val right = if (tool.statusCode == 2) {
                "Done"
            } else {
                val parsedSec = Z1SummaryClient.parseColonDurationSec(tool.eta)
                if (parsedSec != null) {
                    val liveSec = Z1SummaryClient.computeLiveItemEtaSec(
                        baseSec = parsedSec,
                        isActive = (tool.statusCode == 1),
                        liveDeltaSec = liveDeltaSec,
                    )
                    Z1SummaryClient.formatDuration(liveSec, durFmt)
                } else {
                    tool.eta
                }
            }
            "$badge ${tool.toolLabel} · ${tool.name}  ($right)" to col
        }
        if (toolsSig != lastToolsSig || toolRowViews.size != snap.tools.size) {
            lastToolsSig = toolsSig
            layoutToolsList.removeAllViews()
            toolRowViews.clear()
            if (snap.tools.isEmpty()) {
                layoutToolsList.addView(makeRowText("No tool sheet loaded.", muted))
            } else {
                for ((label, col) in toolLabels) {
                    val tv = makeRowText(label, col)
                    toolRowViews.add(tv)
                    layoutToolsList.addView(tv)
                }
            }
        } else {
            for (i in toolLabels.indices) {
                val (label, col) = toolLabels[i]
                toolRowViews[i].text = label
                toolRowViews[i].setTextColor(col)
            }
        }

        // Operations Timeline (live 1 Hz countdown on active op + 1-tap Scheduled Pause toggle;
        // reuse views when structure unchanged so 1 Hz ticks never swallow button taps)
        val opsSig = if (snap.ops.isEmpty()) {
            "empty"
        } else {
            snap.ops.joinToString("|") {
                "${it.index}:${it.toolNumber}:${it.name}:${it.done}:${it.active}:${it.pauseAfter}:${it.pauseEligible}"
            }
        }
        val opLabels = snap.ops.map { op ->
            val (badge, col) = when {
                op.done -> "[DONE]" to muted
                op.active -> "[NOW]" to green
                else -> "[NEXT]" to light
            }
            val right = if (op.done) {
                "Done"
            } else {
                val liveOpSec = Z1SummaryClient.computeLiveItemEtaSec(
                    baseSec = op.etaSec,
                    isActive = op.active,
                    liveDeltaSec = liveDeltaSec,
                )
                Z1SummaryClient.formatDuration(liveOpSec, durFmt)
            }
            "$badge T${op.toolNumber} · ${op.name}  ($right)" to col
        }
        if (opsSig != lastOpsSig || opRowTextViews.size != snap.ops.size) {
            lastOpsSig = opsSig
            layoutOpsList.removeAllViews()
            opRowTextViews.clear()
            if (snap.ops.isEmpty()) {
                layoutOpsList.addView(makeRowText("No operations timeline loaded.", muted))
            } else {
                val density = resources.displayMetrics.density
                for (i in snap.ops.indices) {
                    val op = snap.ops[i]
                    val (label, col) = opLabels[i]
                    val row = LinearLayout(this).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = android.view.Gravity.CENTER_VERTICAL
                        setPadding(0, (3 * density).toInt(), 0, (3 * density).toInt())
                    }
                    val tv = makeRowText(label, col).apply {
                        layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                    }
                    opRowTextViews.add(tv)
                    row.addView(tv)
                    if (op.pauseEligible || op.pauseAfter) {
                        val btn = Button(this).apply {
                            text = if (op.pauseAfter) "⏸ Armed" else "⏸ Pause"
                            isAllCaps = false
                            textSize = 11f
                            setTextColor(Color.parseColor(if (op.pauseAfter) "#111827" else "#FDE68A"))
                            backgroundTintList = android.content.res.ColorStateList.valueOf(
                                Color.parseColor(if (op.pauseAfter) "#F59E0B" else "#334155")
                            )
                            minWidth = 0
                            minimumWidth = 0
                            minHeight = (30 * density).toInt()
                            minimumHeight = (30 * density).toInt()
                            setPadding((8 * density).toInt(), (2 * density).toInt(), (8 * density).toInt(), (2 * density).toInt())
                            setOnClickListener {
                                toggleScheduledPauseForSegment(op.index, op.name)
                            }
                        }
                        row.addView(btn)
                    }
                    layoutOpsList.addView(row)
                }
            }
        } else {
            for (i in opLabels.indices) {
                val (label, col) = opLabels[i]
                opRowTextViews[i].text = label
                opRowTextViews[i].setTextColor(col)
            }
        }
    }

    private fun makeRowText(label: String, color: Int): TextView {
        return TextView(this).apply {
            text = label
            setTextColor(color)
            textSize = 12.5f
            setPadding(0, 5, 0, 5)
        }
    }

    private fun showControlToast(message: String, isError: Boolean = false) {
        uiHandler.removeCallbacks(clearToastRunnable)
        tvCtrlToast.text = message
        tvCtrlToast.setTextColor(
            Color.parseColor(if (isError) "#FCA5A5" else "#6EE7B7"),
        )
        tvCtrlToast.visibility = View.VISIBLE
        uiHandler.postDelayed(clearToastRunnable, if (isError) 3600L else 2400L)
    }

    private fun toggleScheduledPauseForSegment(segmentIndex: Int, opName: String) {
        executor.execute {
            val res = Z1SummaryClient.setScheduledPause(applicationContext, segmentIndex)
            runOnUiThread {
                if (res.ok) {
                    showControlToast("Updated scheduled pause after $opName", isError = false)
                    scheduleQuickRefresh(180L)
                } else {
                    showControlToast(res.message, isError = true)
                }
            }
        }
    }

    private fun toggleScheduledPauseCurrentOp() {
        executor.execute {
            val res = Z1SummaryClient.togglePauseAfterCurrent(applicationContext)
            runOnUiThread {
                if (res.ok) {
                    showControlToast("Toggled scheduled pause after current op", isError = false)
                    scheduleQuickRefresh(180L)
                } else {
                    showControlToast(res.message, isError = true)
                }
            }
        }
    }

    private fun scheduleQuickRefresh(delayMs: Long = 320L) {
        cancelFollowUpRefreshes()
        uiHandler.postDelayed(quickRefreshRunnable, delayMs)
    }

    private fun scheduleActionFollowUpRefreshes(action: String) {
        cancelFollowUpRefreshes()
        val actLow = action.trim().lowercase(Locale.US)
        val delaysMs = if (actLow in setOf(
                "abort", "hold", "suspend", "resume", "unlock",
                "confirm_tool_change", "quick_move", "goto",
            )
        ) {
            longArrayOf(400L, 1800L, 4000L)
        } else {
            longArrayOf(350L, 1500L)
        }
        for (delay in delaysMs) {
            val r = Runnable {
                if (pollingActive && !isFinishing && !isDestroyed) {
                    refreshLiveMonitor(forcePair = false, scheduleNext = false)
                }
            }
            followUpRefreshRunnables.add(r)
            uiHandler.postDelayed(r, delay)
        }
    }

    private fun setControlMode(jogMode: Boolean) {
        ctrlJogMode = jogMode
        cancelAbortGuard()
        layoutCtrlJob.visibility = if (jogMode) View.GONE else View.VISIBLE
        layoutCtrlJog.visibility = if (jogMode) View.VISIBLE else View.GONE

        val activeBg = ColorStateList.valueOf(Color.parseColor("#F59E0B"))
        val inactiveBg = ColorStateList.valueOf(Color.parseColor("#1E293B"))
        val activeTxt = Color.parseColor("#0C0F14")
        val inactiveTxt = Color.parseColor("#E2E8F0")
        btnCtrlTabJob.backgroundTintList = if (!jogMode) activeBg else inactiveBg
        btnCtrlTabJob.setTextColor(if (!jogMode) activeTxt else inactiveTxt)
        btnCtrlTabJog.backgroundTintList = if (jogMode) activeBg else inactiveBg
        btnCtrlTabJog.setTextColor(if (jogMode) activeTxt else inactiveTxt)

        renderControlCard(lastGoodSnap)
    }

    private fun setJogStep(stepMm: Double) {
        ctrlStepMm = stepMm
        val activeBg = ColorStateList.valueOf(Color.parseColor("#F59E0B"))
        val inactiveBg = ColorStateList.valueOf(Color.parseColor("#1E293B"))
        val activeTxt = Color.parseColor("#0C0F14")
        val inactiveTxt = Color.parseColor("#CBD5E1")
        val pairs = listOf(btnStep01 to 0.1, btnStep1 to 1.0, btnStep10 to 10.0)
        for ((btn, v) in pairs) {
            val active = abs(v - stepMm) < 0.01
            btn.backgroundTintList = if (active) activeBg else inactiveBg
            btn.setTextColor(if (active) activeTxt else inactiveTxt)
        }
    }

    private fun cancelAbortGuard() {
        abortArmedUntilMs = 0L
        abortHoldStartMs = 0L
        uiHandler.removeCallbacks(clearAbortArmRunnable)
        uiHandler.removeCallbacks(abortHoldTickRunnable)
        pbAbortHold.progress = 0
        pbAbortHold.visibility = View.GONE
        syncAbortButtonUi()
    }

    private fun syncAbortButtonUi() {
        btnAbortModeToggle.text = if (abortHoldMode) "🛡 Abort: Hold 1.5s" else "🛡 Abort: 2× Tap"
        val now = System.currentTimeMillis()
        val isArmed = !abortHoldMode && abortArmedUntilMs > now
        val isHolding = abortHoldMode && abortHoldStartMs > 0L
        when {
            isHolding -> {
                btnCtrlAbort.text = "HOLDING…"
                btnCtrlAbort.backgroundTintList = ColorStateList.valueOf(Color.parseColor("#DC2626"))
            }
            isArmed -> {
                btnCtrlAbort.text = "CONFIRM ABORT?"
                btnCtrlAbort.backgroundTintList = ColorStateList.valueOf(Color.parseColor("#DC2626"))
            }
            else -> {
                btnCtrlAbort.text = if (abortHoldMode) "⏹ ABORT (Hold)" else "⏹ ABORT (2×)"
                btnCtrlAbort.backgroundTintList = ColorStateList.valueOf(Color.parseColor("#991B1B"))
            }
        }
    }

    private fun dispatchMachineAction(
        payload: JSONObject,
        successMsg: String?,
        refreshAfter: Boolean = true,
        isStreamPulse: Boolean = false,
    ) {
        if (isStreamPulse && !jogPulseInFlight.compareAndSet(false, true)) {
            return
        }
        val appCtx = applicationContext
        actionExecutor.execute {
            val res = try {
                Z1SummaryClient.sendMachineAction(appCtx, payload)
            } finally {
                if (isStreamPulse) jogPulseInFlight.set(false)
            }
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                if (res.ok) {
                    if (!successMsg.isNullOrBlank()) {
                        showControlToast(successMsg, isError = false)
                    }
                    if (refreshAfter) {
                        scheduleActionFollowUpRefreshes(payload.optString("action", ""))
                    }
                } else {
                    showControlToast(res.message, isError = true)
                }
            }
        }
    }

    private fun sendStepJog(dx: Double, dy: Double, dz: Double) {
        val snap = lastGoodSnap
        if (snap == null || !snap.connected || !snap.jogOk) {
            val st = snap?.state ?: "Offline"
            showControlToast("Jog locked while machine is $st", isError = true)
            return
        }
        val feed = when {
            dz != 0.0 -> 500
            ctrlStepMm >= 10.0 -> 1500
            ctrlStepMm >= 1.0 -> 900
            else -> 300
        }
        val payload = JSONObject().put("action", "jog").put("feed", feed)
        val label = buildString {
            if (dx != 0.0) {
                payload.put("dx", dx)
                append(String.format(Locale.US, "X %+.1f", dx))
            }
            if (dy != 0.0) {
                payload.put("dy", dy)
                if (isNotEmpty()) append(" ")
                append(String.format(Locale.US, "Y %+.1f", dy))
            }
            if (dz != 0.0) {
                payload.put("dz", dz)
                if (isNotEmpty()) append(" ")
                append(String.format(Locale.US, "Z %+.1f", dz))
            }
        }
        dispatchMachineAction(payload, "Jog $label mm", refreshAfter = true)
    }

    private fun openGotoDialog(axis: String) {
        val snap = lastGoodSnap
        if (snap == null || !snap.connected || !snap.jogOk) {
            val st = snap?.state ?: "Offline"
            showControlToast("Move locked while machine is $st", isError = true)
            return
        }
        val curVal = when (axis) {
            "X" -> snap.wx
            "Y" -> snap.wy
            else -> snap.wz
        }
        val density = resources.displayMetrics.density
        val pad = (16 * density).toInt()
        var isAbsMode = true

        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, (10 * density).toInt(), pad, 4)
        }
        val modeRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
        }
        val btnAbs = Button(this).apply {
            text = "ABS (Goto)"
            isAllCaps = false
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }
        val btnRel = Button(this).apply {
            text = "REL (Move By)"
            isAllCaps = false
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginStart = (8 * density).toInt()
            }
        }
        modeRow.addView(btnAbs)
        modeRow.addView(btnRel)
        container.addView(modeRow)

        val tvHint = TextView(this).apply {
            text = String.format(Locale.US, "Current %s: %+.2f mm · Enter target work coordinate:", axis, curVal)
            textSize = 12f
            setPadding(0, (10 * density).toInt(), 0, (6 * density).toInt())
        }
        container.addView(tvHint)

        val input = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_NUMBER or
                InputType.TYPE_NUMBER_FLAG_DECIMAL or
                InputType.TYPE_NUMBER_FLAG_SIGNED
            setText(String.format(Locale.US, "%.2f", curVal))
            selectAll()
        }
        container.addView(input)

        val syncModeButtons = {
            val activeBg = ColorStateList.valueOf(Color.parseColor("#F59E0B"))
            val inactiveBg = ColorStateList.valueOf(Color.parseColor("#334155"))
            btnAbs.backgroundTintList = if (isAbsMode) activeBg else inactiveBg
            btnAbs.setTextColor(if (isAbsMode) Color.parseColor("#0C0F14") else Color.WHITE)
            btnRel.backgroundTintList = if (!isAbsMode) activeBg else inactiveBg
            btnRel.setTextColor(if (!isAbsMode) Color.parseColor("#0C0F14") else Color.WHITE)
            tvHint.text = if (isAbsMode) {
                String.format(Locale.US, "Current %s: %+.2f mm · Enter absolute work coordinate (mm):", axis, curVal)
            } else {
                String.format(Locale.US, "Current %s: %+.2f mm · Enter relative distance (±50 mm max):", axis, curVal)
            }
        }
        syncModeButtons()

        btnAbs.setOnClickListener {
            isAbsMode = true
            input.setText(String.format(Locale.US, "%.2f", curVal))
            input.selectAll()
            syncModeButtons()
        }
        btnRel.setOnClickListener {
            isAbsMode = false
            input.setText("")
            syncModeButtons()
        }

        AlertDialog.Builder(this)
            .setTitle("Move $axis Axis")
            .setView(container)
            .setNeutralButton("Zero (0.0)") { _, _ ->
                val axisKey = axis.lowercase(Locale.US)
                val feed = if (axis == "Z") 600 else 1200
                val payload = JSONObject().put("action", "goto").put(axisKey, 0.0).put("feed", feed)
                dispatchMachineAction(payload, "Moving $axis to 0.00 mm")
            }
            .setNegativeButton("Cancel", null)
            .setPositiveButton("GO") { _, _ ->
                val parsed = input.text?.toString()?.trim()?.toDoubleOrNull()
                if (parsed == null || !parsed.isFinite()) {
                    showControlToast("Enter a valid number in mm", isError = true)
                    return@setPositiveButton
                }
                val axisKey = axis.lowercase(Locale.US)
                if (isAbsMode) {
                    val feed = if (axis == "Z") 600 else 1200
                    val payload = JSONObject().put("action", "goto").put(axisKey, parsed).put("feed", feed)
                    dispatchMachineAction(
                        payload,
                        String.format(Locale.US, "Moving %s to %.2f mm", axis, parsed),
                    )
                } else {
                    if (abs(parsed) < 0.001) {
                        showControlToast("Distance must be non-zero", isError = true)
                        return@setPositiveButton
                    }
                    if (abs(parsed) > 50.0) {
                        showControlToast("Relative step capped at ±50 mm", isError = true)
                        return@setPositiveButton
                    }
                    val feed = if (axis == "Z") 500 else 1200
                    val payload = JSONObject().put("action", "jog").put("d$axisKey", parsed).put("feed", feed)
                    dispatchMachineAction(
                        payload,
                        String.format(Locale.US, "Jogging %s %+.2f mm", axis, parsed),
                    )
                }
            }
            .show()
    }

    private fun openQuickMoveDialog() {
        val snap = lastGoodSnap
        if (snap == null || !snap.connected || !snap.jogOk) {
            val st = snap?.state ?: "Offline"
            showControlToast("Quick Move locked while machine is $st", isError = true)
            return
        }
        val labels = arrayOf(
            "Clearance",
            "Work Origin",
            "Anchor 1",
            "Anchor 2",
        )
        val targets = arrayOf("clearance", "work_origin", "anchor1", "anchor2")
        AlertDialog.Builder(this)
            .setTitle("Quick Move")
            .setItems(labels) { _, which ->
                if (which in targets.indices) {
                    val payload = JSONObject()
                        .put("action", "quick_move")
                        .put("target", targets[which])
                    dispatchMachineAction(payload, "Quick Move → ${labels[which]}")
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun wireCameraPanelListeners() {
        syncCameraButtonsUi()
        renderCameraState(CameraStreamState.OFF, null)

        btnCamToggle.setOnClickListener {
            cameraEnabled = !cameraEnabled
            syncCameraButtonsUi()
            if (cameraEnabled) {
                tvCamPlaceholder.text = "Connecting to camera..."
                tvCamPlaceholder.visibility = View.VISIBLE
                cameraController?.start(cameraEnhance, cameraZoom2x)
            } else {
                cameraController?.stop(emitOffState = true)
                ivCamFeed.setImageBitmap(null)
            }
        }

        btnCamEnhance.setOnClickListener {
            cameraEnhance = !cameraEnhance
            Z1Prefs.setCameraEnhance(this, cameraEnhance)
            syncCameraButtonsUi()
            if (cameraEnabled) {
                cameraController?.start(cameraEnhance, cameraZoom2x)
            }
        }

        btnCamZoom.setOnClickListener {
            cameraZoom2x = !cameraZoom2x
            Z1Prefs.setCameraZoom2x(this, cameraZoom2x)
            syncCameraButtonsUi()
            if (cameraEnabled) {
                cameraController?.start(cameraEnhance, cameraZoom2x)
            }
        }
    }

    private fun syncCameraButtonsUi() {
        val activeBg = ColorStateList.valueOf(Color.parseColor("#F59E0B"))
        val inactiveBg = ColorStateList.valueOf(Color.parseColor("#1E293B"))
        val activeTxt = Color.parseColor("#0C0F14")
        val inactiveTxt = Color.parseColor("#E2E8F0")

        layoutCamBody.visibility = if (cameraEnabled) View.VISIBLE else View.GONE
        btnCamToggle.text = if (cameraEnabled) "Hide Camera" else "Show Camera"
        btnCamToggle.backgroundTintList = if (cameraEnabled) activeBg else inactiveBg
        btnCamToggle.setTextColor(if (cameraEnabled) activeTxt else inactiveTxt)

        btnCamEnhance.text = if (cameraEnhance) "Anti-Glare: On" else "Anti-Glare: Off"
        btnCamEnhance.backgroundTintList = if (cameraEnhance) activeBg else inactiveBg
        btnCamEnhance.setTextColor(if (cameraEnhance) activeTxt else inactiveTxt)

        btnCamZoom.text = if (cameraZoom2x) "2× Zoom" else "1× Full"
        btnCamZoom.backgroundTintList = if (cameraZoom2x) activeBg else inactiveBg
        btnCamZoom.setTextColor(if (cameraZoom2x) activeTxt else inactiveTxt)
    }

    private fun renderCameraState(state: CameraStreamState, detail: String?) {
        val muted = Color.parseColor("#94A3B8")
        val amber = Color.parseColor("#F59E0B")
        val green = Color.parseColor("#10B981")
        val red = Color.parseColor("#EF4444")

        when (state) {
            CameraStreamState.OFF -> {
                tvCamStatus.text = "Off"
                tvCamStatus.setTextColor(muted)
            }
            CameraStreamState.CONNECTING -> {
                tvCamStatus.text = "Connecting..."
                tvCamStatus.setTextColor(amber)
                if (ivCamFeed.drawable == null) {
                    tvCamPlaceholder.text = "Connecting to camera..."
                    tvCamPlaceholder.visibility = View.VISIBLE
                }
            }
            CameraStreamState.LIVE -> {
                tvCamStatus.text = "Live"
                tvCamStatus.setTextColor(green)
                tvCamPlaceholder.visibility = View.GONE
            }
            CameraStreamState.UNAVAILABLE -> {
                tvCamStatus.text = "Unavailable"
                tvCamStatus.setTextColor(red)
                if (ivCamFeed.drawable == null) {
                    val hint = detail?.takeIf { it.isNotBlank() }?.let { " ($it)" } ?: ""
                    tvCamPlaceholder.text = "Camera unavailable$hint\nRetrying..."
                    tvCamPlaceholder.visibility = View.VISIBLE
                }
            }
        }
    }

    private fun wireControlPanelListeners() {
        btnCtrlTabJob.setOnClickListener { setControlMode(false) }
        btnCtrlTabJog.setOnClickListener { setControlMode(true) }
        btnCtrlToJog.setOnClickListener { setControlMode(true) }
        btnCtrlToJob.setOnClickListener { setControlMode(false) }

        btnDroX.setOnClickListener { openGotoDialog("X") }
        btnDroY.setOnClickListener { openGotoDialog("Y") }
        btnDroZ.setOnClickListener { openGotoDialog("Z") }

        btnCtrlConfirmTool.setOnClickListener {
            dispatchMachineAction(
                JSONObject().put("action", "confirm_tool_change"),
                "Tool change confirmed",
            )
        }

        btnCtrlHoldResume.setOnClickListener {
            val stLow = lastGoodSnap?.state?.lowercase(Locale.US).orEmpty()
            val isPaused = (lastGoodSnap?.tcWait == true) ||
                stLow in setOf("hold", "pause", "tool", "door", "wait")
            val action = if (isPaused) "resume" else "suspend"
            val msg = if (isPaused) "Resume sent to CNC" else "Feed hold sent to CNC"
            dispatchMachineAction(JSONObject().put("action", action), msg)
        }

        val unlockListener = View.OnClickListener {
            dispatchMachineAction(JSONObject().put("action", "unlock"), "Unlock sent (alarm cleared)")
        }
        btnCtrlUnlockJob.setOnClickListener(unlockListener)
        btnCtrlUnlockJog.setOnClickListener(unlockListener)
        btnCtrlQuickMove.setOnClickListener { openQuickMoveDialog() }
        btnCtrlPauseAfterOp.setOnClickListener { toggleScheduledPauseCurrentOp() }

        btnAbortModeToggle.setOnClickListener {
            abortHoldMode = !abortHoldMode
            Z1Prefs.setAbortHoldMode(this, abortHoldMode)
            cancelAbortGuard()
        }

        btnCtrlAbort.setOnClickListener {
            if (abortHoldMode) return@setOnClickListener
            val now = System.currentTimeMillis()
            if (abortArmedUntilMs > now) {
                cancelAbortGuard()
                dispatchMachineAction(JSONObject().put("action", "abort"), "Abort sent to CNC")
            } else {
                cancelAbortGuard()
                abortArmedUntilMs = now + 3000L
                syncAbortButtonUi()
                uiHandler.postDelayed(clearAbortArmRunnable, 3050L)
            }
        }

        btnCtrlAbort.setOnTouchListener { v, ev ->
            if (!abortHoldMode || !v.isEnabled) return@setOnTouchListener false
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    cancelAbortGuard()
                    abortHoldStartMs = System.currentTimeMillis()
                    syncAbortButtonUi()
                    uiHandler.post(abortHoldTickRunnable)
                    true
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    if (abortHoldStartMs > 0L) {
                        cancelAbortGuard()
                    }
                    true
                }
                else -> false
            }
        }

        btnFeedDown.setOnClickListener {
            dispatchMachineAction(JSONObject().put("action", "feed_down"), "Feed override −10%")
        }
        btnFeedReset.setOnClickListener {
            dispatchMachineAction(JSONObject().put("action", "feed_reset"), "Feed override reset 100%")
        }
        btnFeedUp.setOnClickListener {
            dispatchMachineAction(JSONObject().put("action", "feed_up"), "Feed override +10%")
        }
        btnSpindleDown.setOnClickListener {
            dispatchMachineAction(JSONObject().put("action", "spindle_down"), "Spindle override −10%")
        }
        btnSpindleReset.setOnClickListener {
            dispatchMachineAction(JSONObject().put("action", "spindle_reset"), "Spindle override reset 100%")
        }
        btnSpindleUp.setOnClickListener {
            dispatchMachineAction(JSONObject().put("action", "spindle_up"), "Spindle override +10%")
        }

        btnStep01.setOnClickListener { setJogStep(0.1) }
        btnStep1.setOnClickListener { setJogStep(1.0) }
        btnStep10.setOnClickListener { setJogStep(10.0) }

        // -Y is TOP (back of machine), +Y is BOTTOM (front of machine)
        btnJogYm.setOnClickListener { sendStepJog(0.0, -ctrlStepMm, 0.0) }
        btnJogYp.setOnClickListener { sendStepJog(0.0, ctrlStepMm, 0.0) }
        btnJogXm.setOnClickListener { sendStepJog(-ctrlStepMm, 0.0, 0.0) }
        btnJogXp.setOnClickListener { sendStepJog(ctrlStepMm, 0.0, 0.0) }
        btnJogZp.setOnClickListener { sendStepJog(0.0, 0.0, ctrlStepMm) }
        btnJogZm.setOnClickListener { sendStepJog(0.0, 0.0, -ctrlStepMm) }

        viewXyJoystick.onJogPulse = { dx, dy, feed ->
            val payload = JSONObject().put("action", "jog").put("feed", feed)
            if (abs(dx) > 0.001) payload.put("dx", dx)
            if (abs(dy) > 0.001) payload.put("dy", dy)
            dispatchMachineAction(payload, successMsg = null, refreshAfter = false, isStreamPulse = true)
        }
        viewXyJoystick.onRelease = { scheduleQuickRefresh(280L) }
        viewXyJoystick.onBlockedTap = {
            val st = lastGoodSnap?.state ?: "Offline"
            showControlToast("Jog locked while machine is $st", isError = true)
        }

        viewZLever.onJogPulse = { dz, feed ->
            val payload = JSONObject().put("action", "jog").put("dz", dz).put("feed", feed)
            dispatchMachineAction(payload, successMsg = null, refreshAfter = false, isStreamPulse = true)
        }
        viewZLever.onRelease = { scheduleQuickRefresh(280L) }
        viewZLever.onBlockedTap = {
            val st = lastGoodSnap?.state ?: "Offline"
            showControlToast("Jog locked while machine is $st", isError = true)
        }

        setControlMode(false)
        setJogStep(1.0)
        syncAbortButtonUi()
    }

    private fun renderControlCard(snap: Z1SummarySnapshot?) {
        val connected = snap != null && snap.connected
        val stLow = snap?.state?.lowercase(Locale.US).orEmpty()
        val isAlarm = connected && stLow == "alarm"
        val isWaitingTool = connected && (snap?.tcWait == true || stLow == "tool")
        val isPaused = connected && (isWaitingTool || stLow in setOf("hold", "pause", "tool", "door", "wait"))
        val canJog = connected && (snap?.jogOk == true)

        btnCtrlConfirmTool.visibility = if (isWaitingTool) View.VISIBLE else View.GONE
        btnCtrlConfirmTool.isEnabled = isWaitingTool

        val green = Color.parseColor("#10B981")
        val amber = Color.parseColor("#F59E0B")
        val red = Color.parseColor("#EF4444")
        val muted = Color.parseColor("#94A3B8")

        when {
            !connected -> {
                tvCtrlStatus.text = "OFFLINE"
                tvCtrlStatus.setTextColor(muted)
            }
            isAlarm -> {
                tvCtrlStatus.text = "ALARM · UNLOCK"
                tvCtrlStatus.setTextColor(red)
            }
            ctrlJogMode && canJog -> {
                tvCtrlStatus.text = when {
                    stLow == "run" || stLow == "jog" -> "MOVING…"
                    isPaused -> "JOG READY (PAUSED)"
                    else -> "JOG READY"
                }
                tvCtrlStatus.setTextColor(if (isPaused) amber else green)
            }
            ctrlJogMode -> {
                tvCtrlStatus.text = "LOCKED (${snap?.state ?: "BUSY"})"
                tvCtrlStatus.setTextColor(amber)
            }
            stLow == "run" -> {
                tvCtrlStatus.text = "CUTTING"
                tvCtrlStatus.setTextColor(green)
            }
            isPaused -> {
                tvCtrlStatus.text = if (stLow == "tool") "TOOL SWAP" else "PAUSED"
                tvCtrlStatus.setTextColor(amber)
            }
            else -> {
                tvCtrlStatus.text = (snap?.state ?: "IDLE").uppercase(Locale.US)
                tvCtrlStatus.setTextColor(muted)
            }
        }

        tvDroX.text = String.format(Locale.US, "%+.2f", snap?.wx ?: 0.0)
        tvDroY.text = String.format(Locale.US, "%+.2f", snap?.wy ?: 0.0)
        tvDroZ.text = String.format(Locale.US, "%+.2f", snap?.wz ?: 0.0)

        btnCtrlHoldResume.isEnabled = connected
        btnCtrlHoldResume.text = if (isPaused) "▶ RESUME" else "⏸ HOLD"
        btnCtrlHoldResume.backgroundTintList = ColorStateList.valueOf(
            Color.parseColor(if (isPaused) "#10B981" else "#D97706"),
        )

        btnCtrlAbort.isEnabled = connected

        val unlockBg = ColorStateList.valueOf(Color.parseColor(if (isAlarm) "#F59E0B" else "#1E293B"))
        val unlockTxt = Color.parseColor(if (isAlarm) "#0C0F14" else "#E2E8F0")
        for (uBtn in listOf(btnCtrlUnlockJob, btnCtrlUnlockJog)) {
            uBtn.isEnabled = connected
            uBtn.backgroundTintList = unlockBg
            uBtn.setTextColor(unlockTxt)
        }

        btnFeedReset.text = "FEED ${snap?.feedOv ?: 100}%"
        btnSpindleReset.text = "SPEED ${snap?.spindleOv ?: 100}%"
        for (b in listOf(btnFeedDown, btnFeedReset, btnFeedUp, btnSpindleDown, btnSpindleReset, btnSpindleUp)) {
            b.isEnabled = connected
        }

        for (b in listOf(btnJogYm, btnJogYp, btnJogXm, btnJogXp, btnJogZp, btnJogZm, btnCtrlQuickMove)) {
            b.isEnabled = canJog
        }
        btnCtrlQuickMove.alpha = if (canJog) 1.0f else 0.5f
        btnCtrlQuickMove.text = if (canJog) {
            "📍 Quick Move"
        } else {
            val reason = when {
                !connected -> "Offline"
                isAlarm -> "Unlock first"
                (snap?.rpm ?: 0) >= 10 -> "Spindle on"
                else -> "Idle / Hold only"
            }
            "📍 Quick Move · $reason"
        }

        val spCurArmed = snap?.spCur == true
        val spCurElig = snap?.spCurOk == true
        val spCanToggle = snap != null && snap.reachable && (spCurArmed || spCurElig)
        btnCtrlPauseAfterOp.isEnabled = spCanToggle
        btnCtrlPauseAfterOp.alpha = if (spCanToggle) 1.0f else 0.5f
        btnCtrlPauseAfterOp.text = when {
            spCurArmed -> "⏸ Pause After Op: ARMED (Tap to Clear)"
            spCurElig -> "⏸ Pause After Current Op"
            else -> "⏸ Pause After Op · Unavailable"
        }
        btnCtrlPauseAfterOp.setTextColor(
            Color.parseColor(if (spCurArmed) "#111827" else "#FDE68A"),
        )
        btnCtrlPauseAfterOp.backgroundTintList = android.content.res.ColorStateList.valueOf(
            Color.parseColor(if (spCurArmed) "#F59E0B" else "#1E293B"),
        )
        viewXyJoystick.controlsEnabled = canJog
        viewZLever.controlsEnabled = canJog
        syncAbortButtonUi()
    }

    private fun refreshKeyManagementUi() {
        val lanUrl = Z1Prefs.getServerUrl(this)
        executor.execute {
            val keyId = Z1KeystoreAuth.getKeyId()
            val fp = Z1Prefs.getPinnedFingerprint(this)
            val shortFp = if (fp.length == 64) "${fp.take(16)}...${fp.takeLast(8)}" else "Not paired yet"
            val keys = Z1SummaryClient.listPairedKeys(lanUrl)

            runOnUiThread {
                tvKeyInfo.text = "Device Key ID: $keyId\nPinned TLS: $shortFp"
                pairedKeysList.removeAllViews()
                if (keys == null) {
                    pairedKeysList.addView(makeRowText("Paired keys list is available when connected on local Wi-Fi.", Color.parseColor("#94A3B8")))
                } else if (keys.isEmpty()) {
                    pairedKeysList.addView(makeRowText("No paired keys on server yet. Tap 'Save & Pair' on Wi-Fi.", Color.parseColor("#94A3B8")))
                } else {
                    for (k in keys) {
                        val row = LinearLayout(this).apply {
                            orientation = LinearLayout.HORIZONTAL
                            setPadding(0, 6, 0, 6)
                        }
                        val labelTv = TextView(this).apply {
                            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                            text = "${k.label} (${k.keyId})"
                            setTextColor(Color.parseColor("#E2E8F0"))
                            textSize = 12f
                        }
                        val revokeBtn = Button(this).apply {
                            text = "Revoke"
                            textSize = 11f
                            setBackgroundColor(Color.parseColor("#7F1D1D"))
                            setTextColor(Color.WHITE)
                            setOnClickListener {
                                executor.execute {
                                    Z1SummaryClient.revokePairedKey(lanUrl, k.keyId)
                                    refreshKeyManagementUi()
                                }
                            }
                        }
                        row.addView(labelTv)
                        row.addView(revokeBtn)
                        pairedKeysList.addView(row)
                    }
                }
            }
        }
    }
}
