// ============================================================================
// Makera Z1 Live Job & Tool-Change Monitor (/monitor)
// Standalone & Mobile-First Frontend Client (ES Module, Zero External Deps)
// ============================================================================

const $ = (id) => document.getElementById(id);

const VALID_EINK_VIEWS = ["overview", "clock", "tools", "ops", "preview", "control", "sleep"];
const DEFAULT_POLL_INTERVAL_MS = 3000;
const IDLE_POLL_INTERVAL_MS = 4000;
const SD_TRANSFER_POLL_INTERVAL_MS = 2000;
const HIDDEN_SOUND_POLL_INTERVAL_MS = 6000;
const SD_CLIENT_RETRY_DELAY_MS = 1200;
const VALID_POLL_INTERVALS_MS = [1500, 3000, 5000, 10000];

const els = {
  metaThemeColor: $("metaThemeColor"),
  connPill: $("connPill"),
  connPillText: $("connPillText"),
  statePill: $("statePill"),
  statePillText: $("statePillText"),
  pollRateSelect: $("pollRateSelect"),
  btnSoundToggle: $("btnSoundToggle"),
  btnTestSound: $("btnTestSound"),
  btnOpenCompanion: $("btnOpenCompanion"),
  btnOpenCompanionCard: $("btnOpenCompanionCard"),
  btnThemeToggle: $("btnThemeToggle"),

  // Hero card & active CNC SD banner
  heroCard: $("heroCard"),
  heroAlertBanner: $("heroAlertBanner"),
  heroAlertText: $("heroAlertText"),
  btnHeroResumeDemo: $("btnHeroResumeDemo"),
  btnMuteCurrentAlert: $("btnMuteCurrentAlert"),
  sdMismatchBanner: $("sdMismatchBanner"),
  sdMismatchText: $("sdMismatchText"),
  btnLoadActiveSdJob: $("btnLoadActiveSdJob"),
  heroEyebrow: $("heroEyebrow"),
  heroCountdown: $("heroCountdown"),
  heroSubStatus: $("heroSubStatus"),
  heroEtaClock: $("heroEtaClock"),
  heroToolBadge: $("heroToolBadge"),
  heroRemainingSwaps: $("heroRemainingSwaps"),
  heroToolName: $("heroToolName"),
  heroNextOpName: $("heroNextOpName"),
  heroLineTarget: $("heroLineTarget"),

  // Telemetry strip
  telemActiveTool: $("telemActiveTool"),
  telemFeed: $("telemFeed"),
  telemSpindle: $("telemSpindle"),
  telemWpos: $("telemWpos"),
  telemLines: $("telemLines"),
  telemJobTimes: $("telemJobTimes"),

  // Timeline
  timelineFeedBadge: $("timelineFeedBadge"),
  timelineOverallPct: $("timelineOverallPct"),
  timelineElapsed: $("timelineElapsed"),
  timelineRemaining: $("timelineRemaining"),
  timelineStage: $("timelineStage"),
  timelineMilestones: $("timelineMilestones"),
  timelineTrack: $("timelineTrack"),
  timelinePlayhead: $("timelinePlayhead"),
  segmentsList: $("segmentsList"),

  // Connection
  connDetailText: $("connDetailText"),
  discoveredSelect: $("discoveredSelect"),
  inputHost: $("inputHost"),
  inputPort: $("inputPort"),
  btnConnect: $("btnConnect"),
  btnDisconnect: $("btnDisconnect"),
  connErrorBanner: $("connErrorBanner"),

  // Discreet Demo Simulator Drawer
  demoSimDrawer: $("demoSimDrawer"),
  demoStatusBadge: $("demoStatusBadge"),
  btnStartDemo: $("btnStartDemo"),
  btnPauseDemo: $("btnPauseDemo"),
  btnDemoJumpTool: $("btnDemoJumpTool"),
  btnDemoResumeTool: $("btnDemoResumeTool"),
  btnStopDemo: $("btnStopDemo"),
  demoLiveControls: $("demoLiveControls"),
  demoOverrideSlider: $("demoOverrideSlider"),
  demoOverrideVal: $("demoOverrideVal"),
  demoSpeedGroup: $("demoSpeedGroup"),
  demoSeekSlider: $("demoSeekSlider"),
  demoSeekVal: $("demoSeekVal"),

  // Job loader, CNC SD picker & thumbnail
  jobSelect: $("jobSelect"),
  btnDownloadLocalNc: $("btnDownloadLocalNc"),
  btnBrowseCncFiles: $("btnBrowseCncFiles"),
  ncFileInput: $("ncFileInput"),
  btnBrowseNc: $("btnBrowseNc"),
  cncFilesPanel: $("cncFilesPanel"),
  cncFilesStatus: $("cncFilesStatus"),
  btnRefreshCncFiles: $("btnRefreshCncFiles"),
  btnCloseCncFiles: $("btnCloseCncFiles"),
  cncFilesList: $("cncFilesList"),
  jobThumbnailWrap: $("jobThumbnailWrap"),
  jobThumbnailImg: $("jobThumbnailImg"),
  jobThumbnailPlaceholder: $("jobThumbnailPlaceholder"),
  ncDropZone: $("ncDropZone"),
  loadedJobTitle: $("loadedJobTitle"),
  loadedJobDesc: $("loadedJobDesc"),
  jobMetaPills: $("jobMetaPills"),
  quickLanUrlBox: $("quickLanUrlBox"),
  quickLanUrlText: $("quickLanUrlText"),

  // Companion Modal (6-Tab Xteink Pro + CrossPoint Sleep Screen Preview)
  companionModal: $("companionModal"),
  companionModalTitle: $("companionModalTitle"),
  linkDownloadCrosspointPlugin: $("linkDownloadCrosspointPlugin"),
  linkDownloadCrosspointGuide: $("linkDownloadCrosspointGuide"),
  btnEinkTogglePos: $("btnEinkTogglePos"),
  btnEinkSleepFmt: $("btnEinkSleepFmt"),
  btnRefreshEink: $("btnRefreshEink"),
  linkDownloadEink: $("linkDownloadEink"),
  btnCloseCompanion: $("btnCloseCompanion"),
  einkViewTabs: $("einkViewTabs"),
  btnEinkViewOverview: $("btnEinkViewOverview"),
  btnEinkViewClock: $("btnEinkViewClock"),
  btnEinkViewTools: $("btnEinkViewTools"),
  btnEinkViewOps: $("btnEinkViewOps"),
  btnEinkViewPreview: $("btnEinkViewPreview"),
  btnEinkViewControl: $("btnEinkViewControl"),
  btnEinkViewSleep: $("btnEinkViewSleep"),
  einkPreviewImg: $("einkPreviewImg"),
  einkActiveEndpointLabel: $("einkActiveEndpointLabel"),
  einkBufferMetaText: $("einkBufferMetaText"),
  urlWebApp: $("urlWebApp"),
  urlSleepBmp: $("urlSleepBmp"),
  urlCrosspointHubCatalog: $("urlCrosspointHubCatalog"),
  urlCrosspointCatalog: $("urlCrosspointCatalog"),
  urlSummaryJson: $("urlSummaryJson"),
  urlEinkBin: $("urlEinkBin"),
};

// ----------------------------------------------------------------------------
// Client State
// ----------------------------------------------------------------------------
const state = {
  lastStatus: null,
  prevConnMode: null,
  lastPollMonoMs: performance.now(),
  pollInFlight: false,
  pollIntervalMs: DEFAULT_POLL_INTERVAL_MS,
  pollTimerId: null,
  monotonicElapsedSec: 0,
  monotonicScopeKey: null,
  monotonicLastPct: 0,
  countdownScopeKey: null,
  heroCountdownCeilSec: null,
  jobRemainingCeilSec: null,
  theme: "dark",
  soundEnabled: false,
  audioCtx: null,
  lastAlertSignature: null,
  mutedAlertSignature: null,
  lastChimeMonoMs: 0,
  draggingOverrideUntilMs: 0,
  draggingSeekUntilMs: 0,
  einkModalOpen: false,
  einkView: "overview",
  einkShowPos: false,
  sleepFmt: "12h",
  lastEinkRefreshMs: 0,
  cncFilesLoading: false,
  cncFilesSummaryText: "",
  sdDownloadBusy: false,
  sdDownloadFilename: "",
  wasSdTransferActive: false,
  pendingVisibleWake: false,
  hasHydratedSavedHost: false,
  userEditedHost: false,
  xteinkSelectedBoard: "x4pro",
  xteinkFirmwareInfo: null,
  xteinkUsbBusy: false,
  xteinkTlsPort: 8443,
  esptoolLoaderOverride: null,
  xteinkUsbPortsInfo: null,
  xteinkUsbPollTimerId: null,
  xteinkUsbPollInFlight: false,
  xteinkBaselineEspPorts: null,
  xteinkSessionArrivedPort: null,
  xteinkAuthorizedPorts: [],
  xteinkExplicitPortChosen: null,
  xteinkForcePortPicker: false,
  camEnabled: false,
  camEnhance: false,
  camZoom2x: false,
  camZoom: 1.0,
  camPanX: 0.0,
  camPanY: 0.0,
  camStreamState: "off",
  camWidth: 0,
  camHeight: 0,
  camLastError: "",
  camRetryTimerId: null,
  camStatusTimerId: null,
  camStreamNonce: 0,
  ctrlMode: "job",
  ctrlCollapsed: false,
  ctrlStepMm: 1,
  ctrlAbortHoldMode: false,
  ctrlAbortArmedUntilMs: 0,
  ctrlAbortArmTimerId: null,
  ctrlAbortHoldRafId: null,
  ctrlAbortHoldStartMs: 0,
  ctrlGotoOpen: false,
  ctrlGotoAxis: "X",
  ctrlGotoMode: "abs",
  ctrlQuickMoveOpen: false,
  ctrlToastTimerId: null,
  ctrlJogInFlight: false,
  ctrlLightBusy: false,
  ctrlFastPollTimerId: null,
  ctrlXyPointerId: null,
  ctrlXyTimerId: null,
  ctrlXyVec: null,
  ctrlZPointerId: null,
  ctrlZTimerId: null,
  ctrlZVec: null,
  standaloneMode: false,
  standaloneBackend: null,
  customServerUrl: "",
  customServerToken: "",
  standaloneManifest: null,
  z1UploadBusy: false,
  sdUploadCancelling: false,
};

// ----------------------------------------------------------------------------
// Formatting & Filename Utilities
// ----------------------------------------------------------------------------
function formatDuration(sec, showZero = true) {
  if (sec === null || sec === undefined || !Number.isFinite(sec)) {
    return "--:--";
  }
  const clamped = Math.max(0, Math.round(sec));
  if (clamped === 0 && !showZero) return "00:00";
  const hrs = Math.floor(clamped / 3600);
  const mins = Math.floor((clamped % 3600) / 60);
  const secs = clamped % 60;
  const mm = String(mins).padStart(2, "0");
  const ss = String(secs).padStart(2, "0");
  if (hrs > 0) {
    return `${String(hrs).padStart(2, "0")}:${mm}:${ss}`;
  }
  return `${mm}:${ss}`;
}

function formatClockEta(deltaSec) {
  if (deltaSec === null || deltaSec === undefined || !Number.isFinite(deltaSec) || deltaSec < 0) {
    return "";
  }
  const etaDate = new Date(Date.now() + deltaSec * 1000);
  return etaDate.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function formatBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return "";
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function baseFilename(pathOrName) {
  return String(pathOrName || "")
    .replace(/\\/g, "/")
    .split("/")
    .pop()
    .trim();
}

function stripNcExt(name) {
  return baseFilename(name).replace(/\.(nc|gcode|ngc|tap|cnc|txt)$/i, "");
}

function getJobDisplayTitle(job) {
  if (!job) return "";
  const explicit = String(job.title || job.job_title || "").trim();
  if (explicit) return stripNcExt(explicit) || explicit;
  return stripNcExt(job.filename) || baseFilename(job.filename);
}

function formatSdTransferBytesPair(xfer) {
  const bytesDone = Math.max(0, Number(xfer?.bytes_transferred ?? xfer?.bytes_downloaded ?? 0));
  const bytesTotal = Math.max(0, Number(xfer?.bytes_total || 0));
  if (bytesTotal > 0) {
    return `${formatBytes(bytesDone)} / ${formatBytes(bytesTotal)}`;
  }
  return bytesDone > 0 ? formatBytes(bytesDone) : "";
}

function resolveSdTransferPct(xfer) {
  if (!xfer) return 0;
  const totalBlocks = Math.max(0, Number(xfer.total_blocks || 0));
  const doneBlocks = Math.max(0, Number(xfer.done_blocks || 0));
  const bytesDone = Math.max(0, Number(xfer.bytes_transferred ?? xfer.bytes_downloaded ?? 0));
  const bytesTotal = Math.max(0, Number(xfer.bytes_total || 0));
  if (xfer.pct !== undefined && xfer.pct !== null && Number.isFinite(Number(xfer.pct))) {
    const p = Number(xfer.pct);
    if (p > 0 || totalBlocks > 0 || bytesTotal > 0) {
      return Math.min(100, Math.max(0, p));
    }
  }
  if (totalBlocks > 0) {
    return Math.min(100, Math.max(0, (doneBlocks / totalBlocks) * 100));
  }
  if (bytesTotal > 0) {
    return Math.min(100, Math.max(0, (bytesDone / bytesTotal) * 100));
  }
  return 0;
}

function formatSdTransferStatus(xfer, fallbackFilename = "") {
  if (!xfer || !xfer.active) return "";
  const isUpload = String(xfer.direction || "").toLowerCase() === "upload";
  const stage = String(xfer.stage || "").toLowerCase();
  const totalBlocks = Math.max(0, Number(xfer.total_blocks || 0));
  const doneBlocks = Math.max(0, Number(xfer.done_blocks || 0));
  const attempt = Math.max(1, Number(xfer.attempt || 1));
  const maxAttempts = Math.max(attempt, Number(xfer.max_attempts || 3));
  const fname = baseFilename(xfer.filename || xfer.sd_path || fallbackFilename || "file") || "file";
  const bytesTxt = formatSdTransferBytesPair(xfer);
  const pct = Math.round(resolveSdTransferPct(xfer));

  if (isUpload) {
    if (stage === "checking_md5") {
      return `🔍 Checking MD5 on Z1 (${fname})…`;
    }
    if (stage === "starting") {
      return `▶ Starting job on Z1 (${fname})…`;
    }
    if (totalBlocks > 0 || Number(xfer.bytes_total || 0) > 0) {
      const blocksTxt = totalBlocks > 0 ? `${doneBlocks}/${totalBlocks}` : "";
      const detail = [blocksTxt, bytesTxt].filter(Boolean).join(" · ");
      const retrySuffix = attempt > 1 ? ` · retry ${attempt}/${maxAttempts}` : "";
      return `⬆ Uploading ${pct}%${detail ? ` (${detail})` : ""}${retrySuffix}…`;
    }
    return `⬆ Uploading ${fname} to Z1 SD…`;
  }

  if (totalBlocks > 0) {
    const retrySuffix = attempt > 1 ? ` · retry ${attempt}/${maxAttempts}` : "";
    return `⏳ Downloading ${pct}% (${doneBlocks}/${totalBlocks}${bytesTxt ? ` · ${bytesTxt}` : ""})${retrySuffix}…`;
  }
  const retrySuffix = attempt > 1 ? ` (retry ${attempt}/${maxAttempts})` : "";
  return `⏳ Preparing ${fname} on CNC${retrySuffix}…`;
}

function formatSdTransferLabel(xfer, fallbackFilename = "") {
  return formatSdTransferStatus(xfer, fallbackFilename);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ----------------------------------------------------------------------------
// Theme Management (Dark Industrial CNC <-> 1-Bit E-Ink / Sunlight Mode)
// ----------------------------------------------------------------------------
function initTheme() {
  const params = new URLSearchParams(window.location.search);
  const urlTheme = params.get("theme");
  const saved = localStorage.getItem("z1_monitor_theme");
  const initial = urlTheme === "eink" || (!urlTheme && saved === "eink") ? "eink" : "dark";
  applyTheme(initial);
}

function applyTheme(theme) {
  state.theme = theme === "eink" ? "eink" : "dark";
  if (state.theme === "eink") {
    document.documentElement.setAttribute("data-theme", "eink");
    els.btnThemeToggle.textContent = "◑ Dark CNC Mode";
    els.btnThemeToggle.classList.add("btn-toggle-active");
    if (els.metaThemeColor) els.metaThemeColor.setAttribute("content", "#ffffff");
  } else {
    document.documentElement.removeAttribute("data-theme");
    els.btnThemeToggle.textContent = "◐ E-Ink / Sunlight Mode";
    els.btnThemeToggle.classList.remove("btn-toggle-active");
    if (els.metaThemeColor) els.metaThemeColor.setAttribute("content", "#0c0f14");
  }
  try {
    localStorage.setItem("z1_monitor_theme", state.theme);
  } catch (_) {
    // ignore storage errors in private mode
  }
}

// ----------------------------------------------------------------------------
// Web Audio API Tool-Change Chime + Browser Notifications
// ----------------------------------------------------------------------------
function ensureAudioContext() {
  if (!state.audioCtx && typeof window !== "undefined" && window) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      state.audioCtx = new AudioCtx();
    }
  }
  if (state.audioCtx && state.audioCtx.state === "suspended") {
    state.audioCtx.resume().catch(() => {});
  }
  return state.audioCtx;
}

function playToolChangeChime() {
  const ctx = ensureAudioContext();
  if (!ctx) return;

  const now = ctx.currentTime;
  // Pleasant, clear 4-note ascending shop chime (C5 - E5 - G5 - C6)
  const notes = [
    { freq: 523.25, start: 0.0, dur: 0.22 },
    { freq: 659.25, start: 0.14, dur: 0.24 },
    { freq: 783.99, start: 0.28, dur: 0.28 },
    { freq: 1046.5, start: 0.44, dur: 0.55 },
  ];

  for (const n of notes) {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(n.freq, now + n.start);

    gain.gain.setValueAtTime(0.0001, now + n.start);
    gain.gain.exponentialRampToValueAtTime(0.28, now + n.start + 0.025);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + n.start + n.dur);

    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now + n.start);
    osc.stop(now + n.start + n.dur + 0.03);
  }
}

async function toggleSoundAlerts() {
  state.soundEnabled = !state.soundEnabled;
  updateSoundButtonUi();
  try {
    localStorage.setItem("z1_monitor_sound", state.soundEnabled ? "1" : "0");
  } catch (_) {}
  if (state.pollTimerId !== null || !isUiVisible()) {
    scheduleNextPoll();
  }

  if (state.soundEnabled) {
    ensureAudioContext();
    playToolChangeChime();
    if (
      typeof window !== "undefined" &&
      window &&
      "Notification" in window &&
      typeof Notification !== "undefined" &&
      Notification.permission === "default"
    ) {
      try {
        await Notification.requestPermission();
      } catch (_) {
        // ignore
      }
    }
  }
}

function updateSoundButtonUi() {
  els.btnSoundToggle.textContent = state.soundEnabled ? "🔔 Sound Alert: ON" : "🔔 Sound Alert: OFF";
  els.btnSoundToggle.classList.toggle("btn-toggle-active", state.soundEnabled);
}

function triggerToolChangeAlertIfNeeded(status) {
  const mach = status?.machine || {};
  const ntc = status?.next_tool_change || {};
  const sp = status?.scheduled_pause || {};
  const isWaitingTool = mach.state === "Tool" || Boolean(ntc.waiting_now);
  const isScheduledPauseTriggered = !isWaitingTool && Boolean(sp.triggered_now);

  if (!isWaitingTool && !isScheduledPauseTriggered) {
    state.lastAlertSignature = null;
    state.mutedAlertSignature = null;
    return;
  }

  let sig;
  let notifTitle;
  let notifBody;
  let notifTag;
  if (isWaitingTool) {
    const toolNum = ntc.next_tool_number ?? mach.target_tool ?? mach.active_tool ?? "?";
    const toolName = ntc.next_tool_name || (toolNum === 0 ? "Wireless Probe" : `Tool T${toolNum}`);
    sig = `${status?.job?.filename || "job"}:T${toolNum}:L${ntc.at_line ?? 0}`;
    notifTitle = `🔧 Makera Z1 — Insert T${toolNum}`;
    notifBody = `${toolName}${ntc.next_op_name ? ` · Next: ${ntc.next_op_name}` : ""}`;
    notifTag = "z1-tool-change";
  } else {
    const spName = sp.triggered_segment_name || `Op ${(sp.triggered_segment_index ?? 0) + 1}`;
    sig = `sp:${status?.job?.filename || "job"}:S${sp.triggered_segment_index ?? 0}`;
    notifTitle = "⏸ Makera Z1 — Paused After Op";
    notifBody = `Completed ${spName} · Spindle stopped & Z retracted. Inspect to Resume or Abort.`;
    notifTag = "z1-scheduled-pause";
  }

  const isNewSwap = state.lastAlertSignature !== sig;
  if (isNewSwap) {
    state.lastAlertSignature = sig;
    state.lastChimeMonoMs = performance.now();

    if (state.soundEnabled && state.mutedAlertSignature !== sig) {
      playToolChangeChime();
    }

    if ("Notification" in window && Notification.permission === "granted") {
      try {
        new Notification(notifTitle, {
          body: notifBody,
          tag: notifTag,
          renotify: true,
        });
      } catch (_) {}
    }
  } else if (
    state.soundEnabled &&
    state.mutedAlertSignature !== sig &&
    performance.now() - state.lastChimeMonoMs >= 12000
  ) {
    state.lastChimeMonoMs = performance.now();
    playToolChangeChime();
  }
}

// ----------------------------------------------------------------------------
// API Calls & Visibility-Aware Polling
// ----------------------------------------------------------------------------
function isUiVisible() {
  return !(
    typeof document !== "undefined" &&
    document &&
    (document.hidden === true || document.visibilityState === "hidden")
  );
}

function shouldPollWhileHidden() {
  return Boolean(state.soundEnabled || state.sdDownloadBusy);
}

function getApiBasePrefix() {
  const custom = String(state.customServerUrl || "").trim().replace(/\/+$/, "");
  return custom;
}

function resolveApiUrl(path) {
  const p = String(path || "");
  if (/^https?:\/\//i.test(p)) return p;
  const base = getApiBasePrefix();
  return base ? `${base}${p.startsWith("/") ? p : `/${p}`}` : p;
}

function buildAuthHeaders(extra = {}) {
  const hdrs = { ...extra };
  const tok = String(state.customServerToken || "").trim() || getRemoteAuthToken();
  if (tok && !hdrs.Authorization) {
    hdrs.Authorization = `Bearer ${tok}`;
  }
  return hdrs;
}

function ensureStandaloneBackend() {
  if (!state.standaloneBackend && typeof globalThis !== "undefined" && globalThis.Z1Standalone) {
    state.standaloneBackend = new globalThis.Z1Standalone.StandaloneMonitorBackend(() => {
      if (state.standaloneMode && state.standaloneBackend) {
        ingestStatus(state.standaloneBackend.getStatus());
      }
    });
  }
  return state.standaloneBackend;
}

function enterStandaloneMode(reason = "") {
  const backend = ensureStandaloneBackend();
  if (!backend) return false;
  state.standaloneMode = true;
  if (reason && els.connDetailText) {
    els.connDetailText.textContent = reason;
  }
  syncStandaloneUi();
  ingestStatus(backend.getStatus());
  return true;
}

async function fetchStatus(options = {}) {
  if (state.standaloneMode) {
    const backend = ensureStandaloneBackend();
    if (backend) return backend.getStatus();
  }
  const uiHeader = options && options.backgroundCheck ? "0" : isUiVisible() ? "1" : "0";
  const res = await fetch(resolveApiUrl("/api/monitor/status"), {
    cache: "no-store",
    headers: buildAuthHeaders({ "X-Z1-UI": uiHeader }),
  });
  if (!res.ok) {
    const err = new Error(`HTTP ${res.status}`);
    err.httpStatus = res.status;
    err.isServerError = true;
    throw err;
  }
  return res.json();
}

const apiGetStatus = fetchStatus;

async function apiGetJson(url) {
  if (state.standaloneMode) {
    const backend = ensureStandaloneBackend();
    if (backend && url === "/api/monitor/sd-files") {
      const files = await backend.usb.listSdFiles();
      const activeName = String(backend.usb.sdFilename || "").toLowerCase();
      return {
        ok: true,
        files: files.map((f) => ({
          ...f,
          is_active: Boolean(activeName && f.name.toLowerCase() === activeName),
          already_loaded: backend.jobs.has(f.name),
        })),
      };
    }
  }
  const res = await fetch(resolveApiUrl(url), { cache: "no-store", headers: buildAuthHeaders() });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) {
    const err = new Error(data.detail || data.error || `HTTP ${res.status}`);
    err.httpStatus = res.status;
    err.isServerError = true;
    throw err;
  }
  return data;
}

async function apiPostJson(url, body = {}) {
  if (state.standaloneMode) {
    const backend = ensureStandaloneBackend();
    if (backend) {
      if (url === "/api/monitor/demo") {
        backend.demoAction(body.action, body);
        return backend.getStatus();
      }
      if (url === "/api/monitor/load-nc") {
        backend.registerGcode(body.filename || "job.nc", body.content || body.nc_text || "", body.source || "upload", true);
        return backend.getStatus();
      }
      if (url === "/api/monitor/select-job") {
        if (!backend.selectJob(body.filename)) {
          throw new Error(`Job '${body.filename}' not found`);
        }
        return backend.getStatus();
      }
      if (url === "/api/monitor/disconnect") {
        await backend.usb.disconnect();
        return backend.getStatus();
      }
      if (url === "/api/monitor/sd-download") {
        const rawBytes = await backend.usb.downloadSdFile(body.path);
        const base = baseFilename(body.path) || "job.nc";
        backend.registerGcode(base, rawBytes, "sd_usb", body.select !== false);
        return { ok: true, filename: base, status: backend.getStatus() };
      }
      if (url === "/api/monitor/connect") {
        throw new Error("Wi-Fi TCP :2222 requires the local z1-monitor Python server. Use USB WebSerial or enter a Server URL below.");
      }
    }
  }
  const res = await fetch(resolveApiUrl(url), {
    method: "POST",
    headers: buildAuthHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) {
    const err = new Error(data.detail || data.error || `HTTP ${res.status}`);
    err.httpStatus = res.status;
    err.isServerError = true;
    throw err;
  }
  return data;
}

function getEffectivePollMs(status = state.lastStatus) {
  if (!isUiVisible()) {
    if (state.sdDownloadBusy || state.z1UploadBusy) {
      return SD_TRANSFER_POLL_INTERVAL_MS;
    }
    return HIDDEN_SOUND_POLL_INTERVAL_MS;
  }
  const baseMs = Number(state.pollIntervalMs) || DEFAULT_POLL_INTERVAL_MS;
  if (state.sdDownloadBusy || state.z1UploadBusy || Boolean(status?.sd_transfer?.active)) {
    return Math.min(baseMs, SD_TRANSFER_POLL_INTERVAL_MS);
  }
  if (baseMs !== DEFAULT_POLL_INTERVAL_MS) {
    return baseMs;
  }
  const conn = status?.connection || {};
  const mach = status?.machine || {};
  const mode = String(conn.mode || "disconnected");
  const isIdleOrDisc =
    mode === "disconnected" ||
    (mode === "live" && !conn.connected) ||
    String(mach.state || "Idle") === "Idle";
  return isIdleOrDisc ? IDLE_POLL_INTERVAL_MS : DEFAULT_POLL_INTERVAL_MS;
}

function scheduleNextPoll(customDelayMs = null) {
  if (state.pollTimerId !== null) {
    clearTimeout(state.pollTimerId);
    state.pollTimerId = null;
  }
  if (!isUiVisible() && !shouldPollWhileHidden()) {
    return;
  }
  const delayMs = customDelayMs !== null ? customDelayMs : getEffectivePollMs();
  state.pollTimerId = setTimeout(async () => {
    state.pollTimerId = null;
    if (!isUiVisible() && !shouldPollWhileHidden()) {
      return;
    }
    await pollLoopStep();
    scheduleNextPoll();
  }, delayMs);
}

function ingestStatus(data) {
  if (!data || typeof data !== "object") return;
  if (data.connection || data.machine) {
    state.lastStatus = data;
    state.lastPollMonoMs = performance.now();
    renderAll(data, 0);
    triggerToolChangeAlertIfNeeded(data);
  }
}

async function pollLoopStep(options = {}) {
  if (state.pollInFlight) {
    if (isUiVisible() && !(options && options.backgroundCheck)) {
      state.pendingVisibleWake = true;
    }
    return;
  }
  state.pollInFlight = true;
  state.pendingVisibleWake = false;
  try {
    const data = await fetchStatus(options);
    ingestStatus(data);
  } catch (err) {
    if (!state.standaloneMode && !state.lastStatus && typeof globalThis !== "undefined" && globalThis.Z1Standalone) {
      enterStandaloneMode("Standalone Browser Mode (no local server detected)");
    } else {
      els.connDetailText.textContent = `Backend offline (${err.message})`;
    }
  } finally {
    state.pollInFlight = false;
    if (state.pendingVisibleWake && isUiVisible()) {
      state.pendingVisibleWake = false;
      pollLoopStep().finally(() => {
        scheduleNextPoll();
      });
    }
  }
}

function handleVisibilityChange() {
  if (state.pollTimerId !== null) {
    clearTimeout(state.pollTimerId);
    state.pollTimerId = null;
  }
  if (!isUiVisible()) {
    state.pendingVisibleWake = false;
    if (state.camEnabled) {
      stopCameraStream(false);
    }
    if (shouldPollWhileHidden()) {
      scheduleNextPoll();
    }
    return;
  }
  if (state.camEnabled) {
    startCameraStream();
  }
  pollLoopStep().finally(() => {
    scheduleNextPoll();
  });
}

// ----------------------------------------------------------------------------
// Monotonic Clock & Rendering Logic
// ----------------------------------------------------------------------------
function computeLiveDeltaSec(status, elapsedSincePollSec) {
  const conn = status?.connection || {};
  const mach = status?.machine || {};
  const demo = status?.demo || {};
  if (mach.state !== "Run") return 0;
  const pollIntervalSec = getEffectivePollMs(status) / 1000;
  const cappedWallSec = Math.min(Math.max(0, elapsedSincePollSec), pollIntervalSec + 1.0);
  if (conn.mode === "demo") {
    if (demo.paused) return 0;
    const mult = Number(demo.speed_mult) || 1;
    return cappedWallSec * mult;
  }
  if (conn.mode === "live" && conn.connected) {
    return cappedWallSec;
  }
  return 0;
}

function resolveMonotonicTimings(status, liveDeltaSec) {
  const conn = status?.connection || {};
  const mach = status?.machine || {};
  const job = status?.job || {};
  const ntc = status?.next_tool_change || {};
  const demo = status?.demo || {};

  const mode = String(conn.mode || "disconnected");
  const rawJobName = job.loaded ? job.filename : mach.sd_filename || "";
  const jobKey = baseFilename(rawJobName).toLowerCase() || "__none__";
  const scopeKey = `${mode}|${jobKey}`;

  const serverElapsed = Math.max(0, Number(mach.elapsed_sec || 0));
  const curPct = Math.max(0, Number(job.loaded ? job.overall_pct : mach.file_pct || 0));
  const machState = String(mach.state || "Idle");

  const isModeOrJobChange = state.monotonicScopeKey !== scopeKey;
  const isIdleZero =
    (mode === "disconnected" || machState === "Idle") && serverElapsed === 0 && curPct <= 0.5;
  const isBackwardResetOrSeek =
    serverElapsed < state.monotonicElapsedSec - 8 && curPct < state.monotonicLastPct - 1.0;

  if (isModeOrJobChange || isIdleZero || isBackwardResetOrSeek) {
    state.monotonicScopeKey = scopeKey;
    state.monotonicElapsedSec = serverElapsed;
    state.monotonicLastPct = curPct;
    state.countdownScopeKey = null;
    state.heroCountdownCeilSec = null;
    state.jobRemainingCeilSec = null;
  }

  const effectiveDeltaSec = machState === "Run" ? Math.max(0, liveDeltaSec) : 0;
  const candidateElapsed = serverElapsed + effectiveDeltaSec;
  const displayedElapsed = Math.max(state.monotonicElapsedSec, candidateElapsed);
  state.monotonicElapsedSec = displayedElapsed;
  state.monotonicLastPct = curPct;

  const ovPct = Math.round(Number(mach.feed_override_pct || 100));
  const speedKey = mode === "demo" ? Number(demo.speed_mult || 1).toFixed(2) : "1";
  const cdScope = `${scopeKey}|${job.current_segment_index ?? -1}|${ntc.at_line ?? -1}|${ovPct}|${speedKey}`;
  if (state.countdownScopeKey !== cdScope || machState !== "Run") {
    state.countdownScopeKey = cdScope;
    state.heroCountdownCeilSec = null;
    state.jobRemainingCeilSec = null;
  }

  return { displayedElapsed, effectiveDeltaSec };
}

function clampSteadyCountdown(rawRemainingSec, effectiveDeltaSec, status, ceilField) {
  const candidateRem = Math.max(0, Number(rawRemainingSec || 0) - effectiveDeltaSec);
  const mach = status?.machine || {};
  const conn = status?.connection || {};
  const demo = status?.demo || {};
  if (mach.state !== "Run") {
    state[ceilField] = null;
    return candidateRem;
  }
  const mult = conn.mode === "demo" ? Math.max(1, Number(demo.speed_mult || 1)) : 1;
  const jitterWindowSec = (getEffectivePollMs(status) / 1000 + 2.5) * mult;
  const prevCeil = state[ceilField];
  if (prevCeil !== null && candidateRem > prevCeil && candidateRem - prevCeil <= jitterWindowSec) {
    return prevCeil;
  }
  state[ceilField] = candidateRem;
  return candidateRem;
}

function renderTopPillsAndConnection(status) {
  const conn = status.connection || {};
  const mach = status.machine || {};
  const demo = status.demo || {};
  const mode = conn.mode || "disconnected";
  const liveHost = String(conn.host || conn.saved_host || "").trim();
  const livePort = Number(conn.port || conn.saved_port || 2222) || 2222;
  const savedDeviceLabel = String(conn.saved_device_name || "").trim();

  // Hydrate saved CNC address into #inputHost / #inputPort when fresh browser or phone has none yet
  if (liveHost && !state.userEditedHost && !String(els.inputHost.value || "").trim()) {
    els.inputHost.value = liveHost;
    els.inputPort.value = String(livePort);
    state.hasHydratedSavedHost = true;
  }

  // Auto-open discreet Demo Simulator drawer only when entering demo mode
  if (mode === "demo" && state.prevConnMode !== "demo" && els.demoSimDrawer) {
    els.demoSimDrawer.open = true;
  }
  state.prevConnMode = mode;

  // Connection pill
  els.connPill.className = "status-pill";
  if (mode === "live" && conn.connected) {
    els.connPill.classList.add("conn-live");
    els.connPillText.textContent = `LIVE · Z1 (${liveHost || "LAN"})`;
  } else if (mode === "live" && !conn.connected) {
    els.connPill.classList.add("conn-disconnected");
    els.connPillText.textContent = `RECONNECTING · ${liveHost || "Z1"}`;
  } else if (mode === "demo") {
    els.connPill.classList.add("conn-demo");
    const mult = Number(demo.speed_mult || 1);
    els.connPillText.textContent = mult !== 1 ? `DEMO SIMULATOR (${mult}×)` : "DEMO SIMULATOR";
  } else {
    els.connPill.classList.add("conn-disconnected");
    els.connPillText.textContent = "DISCONNECTED";
  }

  // Machine state pill
  const rawState = String(mach.state || "Idle");
  const upperState = rawState.toUpperCase();
  els.statePill.className = "status-pill";
  if (rawState === "Run") {
    els.statePill.classList.add("state-run");
    els.statePillText.textContent = "RUN · CUTTING";
  } else if (rawState === "Tool" || status.next_tool_change?.waiting_now) {
    els.statePill.classList.add("state-tool");
    els.statePillText.textContent = "🔧 TOOL CHANGE";
  } else if (rawState === "Pause" || rawState === "Hold" || rawState === "Wait") {
    els.statePill.classList.add("state-pause");
    els.statePillText.textContent = `HOLD / ${upperState}`;
  } else if (rawState === "Alarm") {
    els.statePill.classList.add("state-alarm");
    els.statePillText.textContent = "ALARM";
  } else {
    els.statePillText.textContent = upperState;
  }

  // Connection details & buttons
  if (mode === "live") {
    if (conn.connected) {
      const seenTxt =
        conn.last_seen_ms !== null && conn.last_seen_ms !== undefined
          ? `${Math.round(conn.last_seen_ms)} ms ago`
          : "waiting frame…";
      const bgPollNote =
        conn.background_mode && Number(conn.poll_interval_sec) > 2.0
          ? ` · bg ${Number(conn.poll_interval_sec).toFixed(0)}s`
          : "";
      els.connDetailText.textContent = `Connected ${liveHost}:${livePort} · ${seenTxt}${bgPollNote}`;
    } else if (conn.persisted_auto_reconnect) {
      const targetLabel =
        savedDeviceLabel && liveHost && !savedDeviceLabel.includes(liveHost)
          ? `${savedDeviceLabel} (${liveHost}:${livePort})`
          : `${savedDeviceLabel || liveHost || "Makera Z1"}${liveHost && !savedDeviceLabel ? `:${livePort}` : ""}`;
      els.connDetailText.textContent = `Auto-reconnect standing by for ${targetLabel}…`;
    } else {
      els.connDetailText.textContent = `Connecting ${liveHost}:${livePort}…`;
    }
    els.btnDisconnect.disabled = false;
  } else {
    if (mode === "demo") {
      els.connDetailText.textContent = "Demo simulator active";
    } else if (conn.saved_host) {
      const savedHostTxt = String(conn.saved_host).trim();
      const lastTarget =
        savedDeviceLabel && savedHostTxt && !savedDeviceLabel.includes(savedHostTxt)
          ? `${savedDeviceLabel} (${savedHostTxt})`
          : savedDeviceLabel || savedHostTxt;
      els.connDetailText.textContent = `Not connected · Last device: ${lastTarget}`;
    } else {
      els.connDetailText.textContent = "Not connected";
    }
    els.btnDisconnect.disabled = true;
  }

  if (conn.error) {
    els.connErrorBanner.hidden = false;
    els.connErrorBanner.textContent = `Connection Error: ${conn.error}`;
  } else {
    els.connErrorBanner.hidden = true;
  }

  // Enable CNC SD Browser button whenever connected in live or demo mode
  const canBrowseSd = (mode === "live" && Boolean(conn.connected)) || mode === "demo";
  els.btnBrowseCncFiles.disabled = !canBrowseSd || state.cncFilesLoading;
  els.btnBrowseCncFiles.title = canBrowseSd
    ? "Browse and load .NC files from /sd/gcodes/ on the CNC"
    : "Connect to Makera Z1 first to browse /sd/gcodes/";
  syncSdTransferUi(status);

  // Discovered Z1 dropdown (UDP 3333)
  const discovered = Array.isArray(status.discovered) ? status.discovered : [];
  const prevVal = els.discoveredSelect.value;
  const sig = JSON.stringify(discovered.map((d) => `${d.ip}:${d.port}:${d.busy}:${d.name}`));
  if (els.discoveredSelect.dataset.sig !== sig) {
    els.discoveredSelect.dataset.sig = sig;
    els.discoveredSelect.innerHTML = "";
    if (discovered.length === 0) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = "No UDP :3333 broadcast seen yet — enter Z1 IP manually below";
      els.discoveredSelect.appendChild(opt);
    } else {
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = `Discovered ${discovered.length} Makera Z1 on LAN — select to fill IP…`;
      els.discoveredSelect.appendChild(placeholder);

      for (const d of discovered) {
        const opt = document.createElement("option");
        opt.value = `${d.ip}:${d.port || 2222}`;
        const stateNote = d.busy ? "active on LAN" : "available";
        opt.textContent = `${d.name || "Makera Z1"} (${d.ip}:${d.port || 2222}) — ${stateNote}`;
        els.discoveredSelect.appendChild(opt);
      }
      if (prevVal) els.discoveredSelect.value = prevVal;
      if (!els.inputHost.value && !state.userEditedHost && discovered[0]?.ip) {
        els.inputHost.value = discovered[0].ip;
        els.inputPort.value = String(discovered[0].port || 2222);
      }
    }
  }

  // Demo controls state
  const isDemo = mode === "demo" || Boolean(demo.active);
  const isWaitingTool = rawState === "Tool" || Boolean(status.next_tool_change?.waiting_now);
  els.demoStatusBadge.textContent = isDemo
    ? demo.paused
      ? "Paused"
      : isWaitingTool
        ? "Waiting Tool Swap"
        : `Running (${Number(demo.speed_mult || 1)}×)`
    : "Standby";

  els.btnStartDemo.textContent = isDemo ? "↻ Restart Demo Job" : "▶ Start Demo Job";
  els.btnPauseDemo.disabled = !isDemo || isWaitingTool;
  els.btnPauseDemo.textContent = demo.paused ? "▶ Resume" : "⏸ Pause";
  els.btnDemoJumpTool.disabled = !isDemo || (!status.next_tool_change?.has_upcoming && !isWaitingTool);
  els.btnDemoResumeTool.disabled = !(isDemo && isWaitingTool);
  els.btnStopDemo.disabled = !isDemo;
  els.btnHeroResumeDemo.hidden = !(isDemo && isWaitingTool);

  const nowMs = performance.now();
  const ovPct = Math.round(Number(demo.feed_override_pct ?? mach.feed_override_pct ?? 100));
  if (nowMs > state.draggingOverrideUntilMs) {
    els.demoOverrideSlider.value = String(Math.min(250, Math.max(10, ovPct)));
    els.demoOverrideVal.textContent = `${ovPct}%`;
  }
  document.querySelectorAll("[data-override]").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.override) === ovPct);
  });
  const warpVal = Number(demo.speed_mult || 1);
  document.querySelectorAll("[data-warp]").forEach((btn) => {
    btn.classList.toggle("active", isDemo && Math.abs(Number(btn.dataset.warp) - warpVal) < 0.05);
  });

  const overallPct = Number(status.job?.overall_pct ?? mach.file_pct ?? 0);
  if (nowMs > state.draggingSeekUntilMs) {
    els.demoSeekSlider.value = String(Math.min(100, Math.max(0, overallPct)));
    els.demoSeekVal.textContent = `${overallPct.toFixed(1)}%`;
  }
  els.demoSeekSlider.disabled = !isDemo;
  els.timelineTrack.classList.toggle("is-seekable", isDemo);
}

function syncSdTransferUi(status) {
  const xfer = status?.sd_transfer || null;
  const xferActive = Boolean(xfer?.active);
  const isUpload = xferActive && String(xfer?.direction || "").toLowerCase() === "upload";
  const stage = xferActive ? String(xfer?.stage || "").toLowerCase() : "";
  const sdBusy = state.sdDownloadBusy || xferActive;

  // Update dedicated bidirectional SD transfer progress banner in hero card
  const banner = queryRole("sd-transfer-banner");
  const iconEl = queryRole("sd-transfer-icon");
  const headlineEl = queryRole("sd-transfer-headline");
  const metaEl = queryRole("sd-transfer-meta");
  const pctEl = queryRole("sd-transfer-pct");
  const barEl = queryRole("sd-transfer-bar");
  const barFillEl = queryRole("sd-transfer-bar-fill");
  const btnCancel = queryRole("btn-cancel-sd-upload");

  if (!xferActive || !isUpload || !xfer?.cancelable) {
    state.sdUploadCancelling = false;
  }

  if (banner) {
    if (sdBusy) {
      banner.hidden = false;
      banner.classList.toggle("is-upload", isUpload);
      banner.classList.toggle("is-download", !isUpload);

      const fname = baseFilename(xfer?.filename || xfer?.sd_path || state.sdDownloadFilename || "");
      const doneBlocks = Math.max(0, Number(xfer?.done_blocks || 0));
      const totalBlocks = Math.max(0, Number(xfer?.total_blocks || 0));
      const attempt = Math.max(1, Number(xfer?.attempt || 1));
      const maxAttempts = Math.max(attempt, Number(xfer?.max_attempts || 3));
      const bytesTxt = xferActive ? formatSdTransferBytesPair(xfer) : "";
      const pctVal = xferActive ? resolveSdTransferPct(xfer) : 0;
      const pctRound = Math.round(pctVal);

      let icon = "⬇";
      let stageTitle = "Downloading from Z1 SD…";
      let isIndeterminate = !xferActive || (totalBlocks <= 0 && Number(xfer?.bytes_total || 0) <= 0 && pctVal <= 0);
      let pctText = isIndeterminate ? "…" : `${pctRound}%`;

      if (isUpload) {
        if (stage === "checking_md5") {
          icon = "🔍";
          stageTitle = "Checking MD5 on Z1…";
          isIndeterminate = pctVal <= 0;
          pctText = isIndeterminate ? "MD5" : `${pctRound}%`;
        } else if (stage === "starting") {
          icon = "▶";
          stageTitle = "Starting job on Z1…";
          isIndeterminate = pctVal <= 0;
          pctText = isIndeterminate ? "START" : `${pctRound}%`;
        } else {
          icon = "⬆";
          stageTitle = "Uploading to Z1 SD…";
        }
      }

      if (iconEl) iconEl.textContent = icon;
      if (headlineEl) {
        headlineEl.textContent = fname ? `${stageTitle} · ${fname}` : stageTitle;
      }

      const metaParts = [];
      if (bytesTxt) metaParts.push(bytesTxt);
      if (totalBlocks > 0) metaParts.push(`${doneBlocks}/${totalBlocks} blocks`);
      if (attempt > 1) metaParts.push(`retry ${attempt}/${maxAttempts}`);
      if (metaParts.length === 0) {
        if (isUpload && stage === "checking_md5") {
          metaParts.push("Comparing local file hash with /sd/gcodes/…");
        } else if (isUpload && stage === "starting") {
          metaParts.push("Preparing Auto-Blow / Z-Probe and starting job…");
        } else if (isUpload) {
          metaParts.push("Transferring file blocks to Makera Z1…");
        } else {
          metaParts.push("Preparing SD transfer from Makera Z1…");
        }
      }
      if (metaEl) metaEl.textContent = metaParts.join(" · ");
      if (pctEl) pctEl.textContent = pctText;
      if (barEl) barEl.setAttribute("aria-valuenow", String(pctRound));
      if (barFillEl) {
        barFillEl.classList.toggle("is-indeterminate", isIndeterminate);
        barFillEl.style.width = isIndeterminate ? "38%" : `${pctVal.toFixed(1)}%`;
      }

      if (btnCancel) {
        const showCancel = xferActive && isUpload && Boolean(xfer?.cancelable);
        btnCancel.hidden = !showCancel;
        if (showCancel) {
          btnCancel.disabled = Boolean(state.sdUploadCancelling);
          btnCancel.textContent = state.sdUploadCancelling ? "Cancelling…" : "✕ Cancel Upload";
        }
      }
    } else {
      banner.hidden = true;
      banner.classList.remove("is-upload", "is-download");
      if (btnCancel) {
        btnCancel.hidden = true;
        btnCancel.disabled = false;
        btnCancel.textContent = "✕ Cancel Upload";
      }
    }
  }

  if (sdBusy) {
    const label = xferActive
      ? formatSdTransferStatus(xfer, state.sdDownloadFilename)
      : state.sdDownloadFilename
        ? `⏳ Preparing ${baseFilename(state.sdDownloadFilename)} on CNC…`
        : "⏳ Downloading from CNC…";
    if (els.btnLoadActiveSdJob) {
      els.btnLoadActiveSdJob.disabled = true;
      els.btnLoadActiveSdJob.textContent = label;
    }
    if (els.cncFilesPanel && !els.cncFilesPanel.hidden && els.cncFilesStatus) {
      els.cncFilesStatus.textContent = label;
    }
    if (isUpload && state.z1UploadBusy) {
      setZ1UploadStatus(label);
    }
    state.wasSdTransferActive = true;
  } else {
    if (els.btnLoadActiveSdJob) {
      els.btnLoadActiveSdJob.disabled = false;
      els.btnLoadActiveSdJob.textContent = "⬇ Load Active Job from CNC";
    }
    if (state.wasSdTransferActive) {
      state.wasSdTransferActive = false;
      if (
        els.cncFilesPanel &&
        !els.cncFilesPanel.hidden &&
        els.cncFilesStatus &&
        !state.cncFilesLoading
      ) {
        els.cncFilesStatus.textContent = state.cncFilesSummaryText || "Ready";
      }
    }
  }
}

async function cancelActiveSdUpload() {
  if (state.sdUploadCancelling) return;
  const btnCancel = queryRole("btn-cancel-sd-upload");
  state.sdUploadCancelling = true;
  if (btnCancel) {
    btnCancel.disabled = true;
    btnCancel.textContent = "Cancelling…";
  }
  try {
    const res = await fetch(resolveApiUrl("/api/z1/jobs/cancel"), {
      method: "POST",
      headers: buildAuthHeaders(),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    }
    if (state.z1UploadBusy) {
      setZ1UploadStatus("Cancelling upload on Makera Z1…");
    }
    showControlToast("Upload cancellation requested", "ok", 2500);
    scheduleNextPoll(350);
  } catch (err) {
    state.sdUploadCancelling = false;
    if (btnCancel) {
      btnCancel.disabled = false;
      btnCancel.textContent = "✕ Cancel Upload";
    }
    showControlToast(`Cancel upload failed: ${err?.message || err}`, "error", 3500);
    scheduleNextPoll(500);
  }
}

function renderHeroAndTelemetry(status, liveDeltaSec, precomputedTimings = null) {
  const conn = status.connection || {};
  const mach = status.machine || {};
  const job = status.job || {};
  const ntc = status.next_tool_change || {};
  const sp = status.scheduled_pause || {};
  const segs = Array.isArray(status.segments) ? status.segments : [];
  const { displayedElapsed, effectiveDeltaSec } =
    precomputedTimings || resolveMonotonicTimings(status, liveDeltaSec);

  const isWaitingTool = mach.state === "Tool" || Boolean(ntc.waiting_now);
  const isSpTriggered = !isWaitingTool && Boolean(sp.triggered_now);
  const hasUpcoming = Boolean(ntc.has_upcoming);
  const hasUpcomingSp = Boolean(sp.has_upcoming && sp.eta_sec !== null && sp.eta_sec !== undefined);
  const spSoonerThanTc =
    hasUpcomingSp && (!hasUpcoming || ntc.eta_sec === null || ntc.eta_sec === undefined || Number(sp.eta_sec) <= Number(ntc.eta_sec));
  const jobLoaded = Boolean(job.loaded);
  const jobTitle = getJobDisplayTitle(job);

  // Active CNC SD file unpaired banner (1-click load directly from CNC)
  const sdFilename = String(mach.sd_filename || "").trim();
  const sdBase = baseFilename(sdFilename).toLowerCase();
  const loadedBase = jobLoaded ? baseFilename(job.filename).toLowerCase() : "";
  const downloadXferActive = Boolean(
    status.sd_transfer?.active && String(status.sd_transfer?.direction || "").toLowerCase() !== "upload"
  );
  const showSdBanner =
    Boolean(sdBase) &&
    ((conn.mode === "live" && Boolean(conn.connected)) || conn.mode === "demo") &&
    (!jobLoaded || loadedBase !== sdBase || state.sdDownloadBusy || downloadXferActive);

  if (showSdBanner) {
    els.sdMismatchBanner.hidden = false;
    els.sdMismatchText.textContent = `Active CNC file on SD: ${baseFilename(sdFilename)} — load it from the CNC for exact tool-change countdowns.`;
  } else {
    els.sdMismatchBanner.hidden = true;
  }
  syncSdTransferUi(status);

  els.heroCard.classList.remove("is-tool-alert", "is-upcoming-soon", "is-final-tool");

  if (isWaitingTool) {
    els.heroCard.classList.add("is-tool-alert");
    const tNum = ntc.next_tool_number ?? mach.target_tool ?? mach.active_tool ?? "?";
    const tName = ntc.next_tool_name || (tNum === 0 ? "Wireless Probe" : `Tool T${tNum}`);
    els.heroAlertText.textContent = `🔧 TOOL CHANGE NOW — Insert T${tNum} (${tName})`;
    els.heroEyebrow.textContent = "ACTION REQUIRED AT MAKERA Z1";
    els.heroCountdown.textContent = `SWAP T${tNum}`;
    els.heroEtaClock.textContent =
      "Spindle stopped for tool change · Insert tool, tighten collet, and resume probing/cutting.";
    els.heroToolBadge.textContent = `INSERT T${tNum}`;
    const remAfter = Math.max(0, Number(ntc.remaining_tool_changes || 1) - 1);
    els.heroRemainingSwaps.textContent =
      remAfter === 0 ? "Final tool of job" : `+${remAfter} more swap${remAfter === 1 ? "" : "s"} later`;
    els.heroToolName.textContent = tName;
    els.heroNextOpName.textContent = ntc.next_op_name
      ? `Upcoming Pass: ${ntc.next_op_name}`
      : "Waiting for manual tool swap confirmation";
    els.heroLineTarget.textContent = ntc.at_line ? `Paused at G-code Line #${ntc.at_line}` : "";
  } else if (isSpTriggered) {
    els.heroCard.classList.add("is-tool-alert");
    const doneOp = sp.triggered_segment_name || `Op ${(sp.triggered_segment_index ?? 0) + 1}`;
    const nextSeg = segs[(sp.triggered_segment_index ?? -1) + 1];
    els.heroAlertText.textContent = `⏸ PAUSED AFTER OP — ${doneOp} Complete`;
    els.heroEyebrow.textContent = "SCHEDULED PAUSE TRIGGERED";
    els.heroCountdown.textContent = "PAUSED";
    els.heroEtaClock.textContent =
      `Spindle stopped & Z retracted after ${doneOp} · Inspect workpiece, then Resume or Abort.`;
    els.heroToolBadge.textContent = "AUTO HOLD";
    const armedLeft = Array.isArray(sp.armed_segments) ? sp.armed_segments.length : 0;
    els.heroRemainingSwaps.textContent =
      armedLeft > 0
        ? `+${armedLeft} more pause${armedLeft === 1 ? "" : "s"} armed`
        : hasUpcoming
          ? `${Number(ntc.remaining_tool_changes || 1)} tool swap${Number(ntc.remaining_tool_changes || 1) === 1 ? "" : "s"} left`
          : "Inspect to Resume or Abort";
    els.heroToolName.textContent = `Completed: ${doneOp}`;
    els.heroNextOpName.textContent = nextSeg?.name
      ? `Stopped before: ${nextSeg.name}`
      : "Waiting for Resume or Abort";
    els.heroLineTarget.textContent = mach.played_lines ? `Held at G-code Line #${mach.played_lines}` : "";
  } else if (jobLoaded && spSoonerThanTc) {
    const rawSpEta = clampSteadyCountdown(sp.eta_sec, effectiveDeltaSec, status, "heroCountdownCeilSec");
    if (rawSpEta <= 60 && mach.state === "Run") {
      els.heroCard.classList.add("is-upcoming-soon");
    }
    const armedCount = Array.isArray(sp.armed_segments) ? sp.armed_segments.length : 1;
    const spOpName = sp.next_segment_name || `Op ${(sp.next_segment_index ?? 0) + 1}`;
    els.heroEyebrow.textContent = "SCHEDULED PAUSE IN";
    els.heroCountdown.textContent = formatDuration(rawSpEta);
    const clockStr = mach.state === "Run" ? formatClockEta(rawSpEta) : "";
    els.heroEtaClock.textContent = clockStr
      ? `Auto-pause at ~${clockStr} after ${spOpName} (scaled by F ${Math.round(mach.feed_override_pct || 100)}%)`
      : `Paused / Idle · ${formatDuration(rawSpEta)} of cutting before scheduled pause`;
    els.heroToolBadge.textContent = "⏸ AUTO PAUSE";
    els.heroRemainingSwaps.textContent = `${armedCount} scheduled pause${armedCount === 1 ? "" : "s"} armed`;
    els.heroToolName.textContent = `Pause After: ${spOpName}`;
    els.heroNextOpName.textContent = sp.next_op_after_pause
      ? `Stops Before: ${sp.next_op_after_pause}`
      : "Will hold with spindle off & Z retracted";
    els.heroLineTarget.textContent = sp.at_line ? `Triggers at G-code Line #${sp.at_line}` : "";
  } else if (jobLoaded && hasUpcoming) {
    const rawEta = clampSteadyCountdown(ntc.eta_sec, effectiveDeltaSec, status, "heroCountdownCeilSec");
    if (rawEta <= 60 && mach.state === "Run") {
      els.heroCard.classList.add("is-upcoming-soon");
    }
    const tNum = ntc.next_tool_number ?? "?";
    const tName = ntc.next_tool_name || `Tool T${tNum}`;
    const remCount = Number(ntc.remaining_tool_changes || 1);

    els.heroEyebrow.textContent = "NEXT TOOL CHANGE IN";
    els.heroCountdown.textContent = formatDuration(rawEta);
    const clockStr = mach.state === "Run" ? formatClockEta(rawEta) : "";
    els.heroEtaClock.textContent = clockStr
      ? `Estimated tool change pause at ~${clockStr} (scaled by F ${Math.round(mach.feed_override_pct || 100)}%)`
      : `Paused / Idle · ${formatDuration(rawEta)} of cutting before next tool swap`;

    els.heroToolBadge.textContent = `NEXT: T${tNum}`;
    els.heroRemainingSwaps.textContent = `${remCount} tool change${remCount === 1 ? "" : "s"} left`;
    els.heroToolName.textContent = `T${tNum} — ${tName}`;
    els.heroNextOpName.textContent = ntc.next_op_name ? `Next Operation: ${ntc.next_op_name}` : "";
    els.heroLineTarget.textContent = ntc.at_line ? `Scheduled at G-code Line #${ntc.at_line}` : "";
  } else if (jobLoaded) {
    els.heroCard.classList.add("is-final-tool");
    const remJobSec = clampSteadyCountdown(
      job.scaled_remaining_sec,
      effectiveDeltaSec,
      status,
      "jobRemainingCeilSec"
    );
    const pct = Number(job.overall_pct ?? 0);
    const isFinished = pct >= 99.9 && mach.state !== "Run";

    els.heroEyebrow.textContent = "✓ FINAL TOOL ACTIVE — NO MORE TOOL CHANGES";
    els.heroCountdown.textContent = isFinished ? "DONE ✓" : formatDuration(remJobSec);
    const clockStr = !isFinished && mach.state === "Run" ? formatClockEta(remJobSec) : "";
    els.heroEtaClock.textContent = isFinished
      ? `Job complete (${jobTitle || "Finished"})`
      : clockStr
        ? `Countdown to Job Finish · Est. completion at ~${clockStr}`
        : "Countdown to Job Finish · Zero manual swaps remaining";

    const activeSeg = segs.find((s) => s.status === "active") || segs[segs.length - 1];
    const activeToolNum = mach.active_tool >= 0 ? mach.active_tool : activeSeg?.tool_number ?? "—";
    const resolvedToolName = job.active_tool_name || activeSeg?.tool_name || "";
    els.heroToolBadge.textContent = `FINAL: T${activeToolNum}`;
    els.heroRemainingSwaps.textContent = "0 tool changes left";
    els.heroToolName.textContent = resolvedToolName
      ? `T${activeToolNum} — ${resolvedToolName}`
      : "Final Tool Cutting to Completion";
    els.heroNextOpName.textContent = activeSeg?.name
      ? `Current Pass: ${activeSeg.name}`
      : `Job: ${jobTitle || baseFilename(job.filename)}`;
    els.heroLineTarget.textContent = `Total Job Lines: ${job.total_lines || 0}`;
  } else {
    // No local .nc timeline loaded yet
    const sdTitle = stripNcExt(sdFilename);
    els.heroEyebrow.textContent = sdTitle ? `LIVE CNC JOB: ${sdTitle}` : "NEXT TOOL CHANGE IN";
    els.heroCountdown.textContent = mach.file_pct > 0 ? `${Math.round(mach.file_pct)}%` : "--:--";
    els.heroEtaClock.textContent = sdFilename
      ? `Running ${baseFilename(sdFilename)} on Z1 — click Load Active Job from CNC above for exact tool-change countdowns!`
      : "Connect to your Makera Z1 on Wi-Fi or load an .NC file below.";
    els.heroToolBadge.textContent = mach.active_tool >= 0 ? `T${mach.active_tool}` : "T—";
    els.heroRemainingSwaps.textContent = "Load .NC for tool schedule";
    els.heroToolName.textContent = sdTitle || "Ready to Monitor";
    els.heroNextOpName.textContent =
      "Load directly from the Makera Z1 SD card or drop any CoinCAM / Makera Studio .NC file below.";
    els.heroLineTarget.textContent = "";
  }

  // Telemetry strip
  els.telemActiveTool.textContent =
    mach.active_tool !== null && mach.active_tool !== undefined && mach.active_tool >= 0
      ? `T${mach.active_tool}${mach.tlo_mm ? ` (TLO ${Number(mach.tlo_mm).toFixed(2)})` : ""}`
      : "None / Unclamped";

  const ov = Math.round(Number(mach.feed_override_pct || 100));
  const fCur = Math.round(Number(mach.feed_cur || 0));
  els.telemFeed.textContent = `${fCur} mm/m · F ${ov}%`;

  const rpm = Math.round(Number(mach.rpm || 0));
  const sov = Math.round(Number(mach.spindle_override_pct || 100));
  els.telemSpindle.textContent = sov !== 100 ? `${rpm} RPM · S ${sov}%` : `${rpm} RPM`;

  const wpos = Array.isArray(mach.wpos) ? mach.wpos : [0, 0, 0];
  els.telemWpos.textContent = `${Number(wpos[0] || 0).toFixed(2)}, ${Number(wpos[1] || 0).toFixed(2)}, ${Number(wpos[2] || 0).toFixed(2)}`;

  const pLine = Number(mach.played_lines || 0);
  const totLines = Number(job.total_lines || 0);
  const pctDisp = Number(job.loaded ? job.overall_pct : mach.file_pct || 0).toFixed(1);
  els.telemLines.textContent = totLines > 0 ? `L${pLine} / ${totLines} (${pctDisp}%)` : `L${pLine} · ${pctDisp}%`;

  const remTot = jobLoaded
    ? clampSteadyCountdown(job.scaled_remaining_sec, effectiveDeltaSec, status, "jobRemainingCeilSec")
    : null;
  els.telemJobTimes.textContent = `${formatDuration(displayedElapsed)} / ${remTot !== null ? formatDuration(remTot) : "--:--"}`;
}

function renderTimelineAndSegments(status, liveDeltaSec, precomputedTimings = null) {
  const mach = status.machine || {};
  const job = status.job || {};
  const segs = Array.isArray(status.segments) ? status.segments : [];
  const ov = Math.round(Number(mach.feed_override_pct || 100));
  const { displayedElapsed, effectiveDeltaSec } =
    precomputedTimings || resolveMonotonicTimings(status, liveDeltaSec);

  els.timelineFeedBadge.textContent = `F ${ov}%`;
  els.timelineFeedBadge.classList.toggle("is-scaled", ov !== 100);

  const overallPct = Number(job.loaded ? job.overall_pct : mach.file_pct || 0);
  const remSec = job.loaded
    ? clampSteadyCountdown(job.scaled_remaining_sec, effectiveDeltaSec, status, "jobRemainingCeilSec")
    : null;

  els.timelineOverallPct.textContent = `${overallPct.toFixed(1)}%`;
  els.timelineElapsed.textContent = formatDuration(displayedElapsed);
  els.timelineRemaining.textContent = remSec !== null ? formatDuration(remSec) : "--:--";

  if (!job.loaded || segs.length === 0) {
    els.timelineMilestones.innerHTML = "";
    els.timelinePlayhead.style.left = `${Math.min(100, Math.max(0, overallPct))}%`;
    if (els.timelineTrack.dataset.sig !== "empty") {
      els.timelineTrack.dataset.sig = "empty";
      els.timelineTrack.innerHTML = `
        <div class="timeline-seg" style="width:100%; justify-content:center;">
          <span class="timeline-seg-label">No .NC timeline loaded — connect to Makera Z1 or load a .NC file below</span>
        </div>`;
    }
    els.segmentsList.innerHTML = "";
    return;
  }

  // Compute proportional visual widths (with tiny floor so rapid/probe ops remain visible)
  const rawDurs = segs.map((s) => Math.max(0.5, Number(s.base_duration_sec || 1)));
  const totalRaw = rawDurs.reduce((a, b) => a + b, 0) || 1;
  const minFloorPct = Math.min(3.0, 40 / segs.length);
  const prelim = rawDurs.map((d) => Math.max(minFloorPct, (d / totalRaw) * 100));
  const prelimSum = prelim.reduce((a, b) => a + b, 0) || 100;
  const visualPcts = prelim.map((p) => (p / prelimSum) * 100);

  // Build cumulative visual boundaries
  const segStartsPct = [];
  let accPct = 0;
  for (const w of visualPcts) {
    segStartsPct.push(accPct);
    accPct += w;
  }

  // Render proportional bar structure when segment list signature changes
  const structSig = segs
    .map((s, i) => `${s.index}:${s.name}:${s.tool_number}:${s.requires_tool_change}:${visualPcts[i].toFixed(2)}`)
    .join("|");

  if (els.timelineTrack.dataset.sig !== structSig) {
    els.timelineTrack.dataset.sig = structSig;
    els.timelineTrack.innerHTML = segs
      .map((s, i) => {
        const boundaryCls = s.requires_tool_change && i > 0 ? "has-tool-boundary" : "";
        const label = visualPcts[i] >= 8 ? `T${s.tool_number} · ${escapeHtml(s.name)}` : `T${s.tool_number}`;
        return `
          <div class="timeline-seg ${boundaryCls}" id="tseg-${i}" style="width:${visualPcts[i].toFixed(3)}%;"
               title="#${i + 1} ${escapeHtml(s.name)} (T${s.tool_number} ${escapeHtml(s.tool_name || "")})">
            <div class="timeline-seg-fill" id="tseg-fill-${i}"></div>
            <span class="timeline-seg-label">${label}</span>
          </div>`;
      })
      .join("");
  }

  // Update each segment's live fill + compute playhead visual position
  let playheadPct = Math.min(100, Math.max(0, overallPct));
  let cumRemainingBeforeSeg = 0;
  const milestoneHtml = [];

  for (let i = 0; i < segs.length; i++) {
    const s = segs[i];
    const segEl = $(`tseg-${i}`);
    const fillEl = $(`tseg-fill-${i}`);
    const p = Math.min(100, Math.max(0, Number(s.progress_pct || 0)));

    if (segEl) {
      segEl.classList.remove("seg-completed", "seg-active", "seg-waiting_tool", "seg-upcoming");
      segEl.classList.add(`seg-${s.status || "upcoming"}`);
      segEl.classList.toggle("has-pause-after", Boolean(s.pause_after));
    }
    if (fillEl) {
      fillEl.style.width = `${s.status === "completed" ? 100 : p}%`;
    }

    if (s.status === "active" || s.status === "waiting_tool") {
      playheadPct = segStartsPct[i] + (p / 100) * visualPcts[i];
    } else if (i === segs.length - 1 && s.status === "completed") {
      playheadPct = 100;
    }

    // Place T# milestone pin on every tool-change boundary
    if (s.requires_tool_change && i > 0) {
      const pinPct = segStartsPct[i];
      const edgeCls = pinPct < 8 ? "pin-left-edge" : pinPct > 92 ? "pin-right-edge" : "";
      const isPassed = s.status === "completed" || s.status === "active";
      const isNow = s.status === "waiting_tool";
      const etaToHere = Math.max(0, cumRemainingBeforeSeg - effectiveDeltaSec);

      let tagText = `T${s.tool_number} · -${formatDuration(etaToHere)}`;
      if (isNow) {
        tagText = `🔧 T${s.tool_number} NOW!`;
      } else if (isPassed) {
        tagText = `✓ T${s.tool_number}`;
      }

      const stateCls = isNow ? "is-now" : isPassed ? "is-passed" : "";
      milestoneHtml.push(`
        <div class="milestone-pin ${edgeCls} ${stateCls}" style="left:${pinPct.toFixed(2)}%;"
             title="Tool Change at Line #${s.start_line}: Insert T${s.tool_number} (${escapeHtml(s.tool_name || "")}) for ${escapeHtml(s.name)}">
          <div class="milestone-tag">${tagText}</div>
          <div class="milestone-stem"></div>
        </div>`);
    }

    if (s.status !== "completed") {
      cumRemainingBeforeSeg += Math.max(0, Number(s.scaled_remaining_sec ?? s.scaled_duration_sec ?? 0));
    }

    // Place scheduled pause marker pin at the right edge of any armed operation
    if (s.pause_after && i < segs.length - 1) {
      const pausePinPct = segStartsPct[i] + visualPcts[i];
      const pauseEdgeCls = pausePinPct < 8 ? "pin-left-edge" : pausePinPct > 92 ? "pin-right-edge" : "";
      const etaToPause = Math.max(0, cumRemainingBeforeSeg - effectiveDeltaSec);
      milestoneHtml.push(`
        <div class="milestone-pin is-sched-pause ${pauseEdgeCls}" style="left:${pausePinPct.toFixed(2)}%;"
             title="Scheduled Auto-Pause after #${i + 1} ${escapeHtml(s.name)} (Line #${s.end_line})">
          <div class="milestone-tag">⏸ -${formatDuration(etaToPause)}</div>
          <div class="milestone-stem"></div>
        </div>`);
    }
  }

  els.timelineMilestones.innerHTML = milestoneHtml.join("");
  els.timelinePlayhead.style.left = `${Math.min(100, Math.max(0, playheadPct)).toFixed(2)}%`;

  // Render ordered operation rows
  els.segmentsList.innerHTML = segs
    .map((s, i) => {
      const st = s.status || "upcoming";
      let badgeLabel = "Upcoming";
      if (st === "completed") badgeLabel = "Completed ✓";
      else if (st === "active") badgeLabel = "Cutting Now ▶";
      else if (st === "waiting_tool") badgeLabel = "Tool Change 🔧";

      const p = Math.min(100, Math.max(0, Number(s.progress_pct || 0)));
      const scaledDur = Number(s.scaled_duration_sec || s.base_duration_sec || 0);
      const rawRem = Number(s.scaled_remaining_sec ?? scaledDur);
      const adjRem = st === "active" ? Math.max(0, rawRem - effectiveDeltaSec) : rawRem;

      const timeStr =
        st === "completed"
          ? `Done (${formatDuration(scaledDur)})`
          : st === "active"
            ? `${formatDuration(adjRem)} left`
            : formatDuration(scaledDur);

      const swapFlag =
        s.requires_tool_change && i > 0 ? `<span title="Manual Tool Swap Required">🔧 Tool Swap · </span>` : "";
      const isPauseArmed = Boolean(s.pause_after);
      const isPauseEligible = Boolean(s.pause_after_eligible);
      const pauseBtnHtml =
        isPauseEligible || isPauseArmed
          ? `<button type="button" class="btn-seg-pause ${isPauseArmed ? "is-armed" : ""}" data-action="toggle-pause-after" data-seg-idx="${s.index}" aria-pressed="${isPauseArmed ? "true" : "false"}" title="${isPauseArmed ? "Cancel scheduled pause after this operation" : "Automatically pause (spindle off + Z retract) when this operation completes"}">${isPauseArmed ? "⏸ Pause Armed" : "⏸ Pause after"}</button>`
          : "";

      return `
        <div class="seg-card seg-${st} ${isPauseArmed ? "seg-pause-armed" : ""}">
          <span class="seg-status-badge seg-status-${st}">${badgeLabel}</span>
          <div class="seg-info-main">
            <div class="seg-name-row">
              <span>#${i + 1} · ${escapeHtml(s.name)}</span>
            </div>
            <div class="seg-sub-meta">Lines ${s.start_line}–${s.end_line} · Base ${formatDuration(s.base_duration_sec)}</div>
          </div>
          <span class="seg-tool-chip ${s.requires_tool_change && i > 0 ? "requires-swap" : ""}">
            ${swapFlag}T${s.tool_number} · ${escapeHtml(s.tool_name || `Tool ${s.tool_number}`)}
          </span>
          <div class="seg-progress-wrap">
            <div class="seg-progress-bar">
              <div class="seg-progress-fill" style="width:${p.toFixed(1)}%;"></div>
            </div>
            <span style="font-family:var(--font-mono); font-size:11.5px; min-width:38px; text-align:right;">${Math.round(p)}%</span>
          </div>
          <div class="seg-time-col">
            <span>${timeStr}</span>
            ${pauseBtnHtml}
          </div>
        </div>`;
    })
    .join("");
}

function renderJobLoaderAndUrls(status) {
  const job = status.job || {};
  const segs = Array.isArray(status.segments) ? status.segments : [];
  const regJobs = Array.isArray(status.available_jobs)
    ? status.available_jobs
    : Array.isArray(status.registered_jobs)
      ? status.registered_jobs
      : [];

  // Enable Save .NC button whenever a job is loaded locally
  const hasLoadedNc = Boolean(job.loaded && job.filename);
  els.btnDownloadLocalNc.disabled = !hasLoadedNc;

  // Registered jobs dropdown
  const regSig =
    JSON.stringify(regJobs.map((j) => `${j.filename}:${j.title || ""}:${j.total_lines}`)) +
    `|cur:${job.filename || ""}`;
  if (els.jobSelect.dataset.sig !== regSig) {
    els.jobSelect.dataset.sig = regSig;
    els.jobSelect.innerHTML = "";
    const opt0 = document.createElement("option");
    opt0.value = "";
    opt0.textContent = regJobs.length ? `Switch Loaded Job (${regJobs.length})…` : "No loaded .NC jobs yet";
    els.jobSelect.appendChild(opt0);

    for (const rj of regJobs) {
      const opt = document.createElement("option");
      opt.value = rj.filename;
      const dispTitle = getJobDisplayTitle(rj);
      opt.textContent = `${dispTitle} (${rj.source || "gcode"} · ${formatDuration(rj.base_total_sec)})`;
      if (job.filename && rj.filename === job.filename) {
        opt.selected = true;
      }
      els.jobSelect.appendChild(opt);
    }
  }

  // Thumbnail
  if (job.loaded && job.thumbnail_data_url) {
    if (els.jobThumbnailImg.getAttribute("src") !== job.thumbnail_data_url) {
      els.jobThumbnailImg.setAttribute("src", job.thumbnail_data_url);
    }
    els.jobThumbnailImg.hidden = false;
    els.jobThumbnailPlaceholder.hidden = true;
  } else {
    els.jobThumbnailImg.hidden = true;
    els.jobThumbnailPlaceholder.hidden = false;
  }

  // Job metadata box
  if (job.loaded) {
    const swaps = segs.filter((s, idx) => idx > 0 && s.requires_tool_change).length;
    const titleStr = getJobDisplayTitle(job);
    els.loadedJobTitle.textContent = titleStr || baseFilename(job.filename);
    els.loadedJobDesc.textContent = `File: ${baseFilename(job.filename)} (${job.source || "loaded"}) · Active timeline paired!`;
    els.jobMetaPills.innerHTML = `
      <span class="meta-chip">${job.total_lines || 0} lines</span>
      <span class="meta-chip">${segs.length} pass${segs.length === 1 ? "" : "es"}</span>
      <span class="meta-chip">🔧 ${swaps} tool change${swaps === 1 ? "" : "s"}</span>
      <span class="meta-chip">Base ${formatDuration(job.base_total_sec)}</span>
      <span class="meta-chip">Scaled ${formatDuration(job.scaled_total_sec)}</span>
    `;
  }

  // LAN & Companion URLs
  const origin =
    window.location.origin ||
    (window.location.host
      ? `${window.location.protocol || "http:"}//${window.location.host}`
      : "http://127.0.0.1:8421");
  const urls = status.lan_urls || {};
  const comp = status.companion || {};
  const webUrl = urls.web_app || `${origin}/monitor`;
  const sleepBmpUrl = comp.sleep_bmp_url || `${origin}/api/monitor/sleep.bmp?orient=landscape&fmt=12h`;
  const pluginZipUrl = comp.crosspoint_plugin_zip_url || "/api/monitor/crosspoint/plugin.zip";
  const hubCatUrl =
    comp.crosspoint_hub_catalog_url ||
    urls.crosspoint_hub_catalog_url ||
    `${origin}/api/monitor/crosspoint/hub/catalog.json`;
  const catUrl = urls.crosspoint_catalog || `${origin}/api/monitor/crosspoint/catalog.json`;
  const sumUrl = urls.summary_json || `${origin}/api/monitor/summary`;
  const binUrl = urls.eink_bin || `${origin}/api/monitor/eink.bin`;

  els.quickLanUrlText.textContent = webUrl;
  const fwBanner = document.querySelector?.('[data-role="fw-mismatch-banner"]');
  if (fwBanner) {
    const clients = Array.isArray(status?.companion_clients) ? status.companion_clients : [];
    const mismatched = clients.filter((c) => c && c.mismatch);
    if (mismatched.length > 0) {
      const desc = mismatched
        .map((c) => {
          const hostTag = c.ip ? ` (${c.ip})` : "";
          const cur = c.fw_version === "legacy" ? "legacy" : `v${c.fw_version}`;
          return `${c.device}${hostTag}: ${cur} → v${c.expected_version}`;
        })
        .join(" · ");
      fwBanner.textContent = `⚠ Companion firmware update needed — ${desc}`;
      fwBanner.hidden = false;
    } else {
      fwBanner.hidden = true;
      fwBanner.textContent = "";
    }
  }
  els.urlWebApp.textContent = webUrl;
  els.urlSleepBmp.textContent = sleepBmpUrl;
  els.urlCrosspointHubCatalog.textContent = hubCatUrl;
  els.urlCrosspointCatalog.textContent = catUrl;
  els.urlSummaryJson.textContent = sumUrl;
  els.urlEinkBin.textContent = binUrl;
  if (els.linkDownloadCrosspointPlugin) els.linkDownloadCrosspointPlugin.href = pluginZipUrl;
  if (els.linkDownloadCrosspointGuide) els.linkDownloadCrosspointGuide.href = pluginZipUrl;

  if (
    state.einkModalOpen &&
    performance.now() - state.lastEinkRefreshMs > Math.max(3000, getEffectivePollMs(status))
  ) {
    refreshEinkPreview();
  }
  syncSdTransferUi(status);
}

function renderAll(status, liveDeltaSec) {
  const timings = resolveMonotonicTimings(status, liveDeltaSec);
  renderTopPillsAndConnection(status);
  renderHeroAndTelemetry(status, liveDeltaSec, timings);
  renderTimelineAndSegments(status, liveDeltaSec, timings);
  renderControlPanel(status);
  renderJobLoaderAndUrls(status);
  syncStandaloneUi();
}

// ----------------------------------------------------------------------------
// CNC SD File Listing, Direct Download & Local .NC Save
// ----------------------------------------------------------------------------
function triggerBrowserNcDownload(filename, explicitUrl = null) {
  const safeName = baseFilename(filename) || "job.nc";
  if (state.standaloneMode && state.standaloneBackend?.jobs?.has(safeName)) {
    const jobEntry = state.standaloneBackend.jobs.get(safeName);
    const blob = new Blob([jobEntry.rawBytes], { type: "text/plain;charset=utf-8" });
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = safeName;
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      a.remove();
      URL.revokeObjectURL(objUrl);
    }, 500);
    return;
  }
  const href = explicitUrl ? resolveApiUrl(explicitUrl) : resolveApiUrl(`/api/monitor/jobs/${encodeURIComponent(safeName)}/raw`);
  const a = document.createElement("a");
  a.href = href;
  a.download = safeName;
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  setTimeout(() => a.remove(), 250);
}

async function fetchAndRenderCncFiles(silent = false) {
  if (state.cncFilesLoading) return;
  state.cncFilesLoading = true;
  if (!silent && !(state.sdDownloadBusy || state.lastStatus?.sd_transfer?.active)) {
    els.cncFilesStatus.textContent = "Reading /sd/gcodes/…";
  }
  try {
    const data = await apiGetJson("/api/monitor/sd-files");
    const files = Array.isArray(data.files) ? data.files : [];
    const summaryText = `${files.length} file${files.length === 1 ? "" : "s"} on CNC`;
    state.cncFilesSummaryText = summaryText;
    if (!(state.sdDownloadBusy || state.lastStatus?.sd_transfer?.active)) {
      els.cncFilesStatus.textContent = summaryText;
    }

    if (files.length === 0) {
      els.cncFilesList.innerHTML = `<div style="font-size:12px; color:var(--text-muted); padding:6px 2px;">No .nc / .gcode files found in <code>/sd/gcodes/</code>.</div>`;
      return;
    }

    els.cncFilesList.innerHTML = files
      .map((f) => {
        const name = baseFilename(f.name || f.path);
        const path = f.path || name;
        const sizeTxt = f.size_bytes !== undefined && f.size_bytes !== null ? formatBytes(f.size_bytes) : "";
        const activeBadge = f.is_active ? `<span class="cnc-badge cnc-badge-active">Active</span>` : "";
        const loadedBadge = f.already_loaded ? `<span class="cnc-badge cnc-badge-loaded">Loaded</span>` : "";
        return `
          <div class="cnc-file-row ${f.is_active ? "is-active" : ""}">
            <div class="cnc-file-info">
              <span class="cnc-file-name">${escapeHtml(name)}</span>
              ${sizeTxt ? `<span class="cnc-file-size">${escapeHtml(sizeTxt)}</span>` : ""}
              ${activeBadge}
              ${loadedBadge}
            </div>
            <div class="cnc-file-actions">
              <button type="button" class="btn btn-sm btn-primary" data-sd-load="${escapeHtml(path)}">
                ${f.already_loaded ? "Select" : "Load"}
              </button>
              <button type="button" class="btn btn-sm"
                      data-sd-save="${escapeHtml(path)}"
                      data-sd-name="${escapeHtml(name)}"
                      data-sd-loaded="${f.already_loaded ? "1" : "0"}">
                ⬇ Download .nc
              </button>
            </div>
          </div>`;
      })
      .join("");
  } catch (err) {
    if (!(state.sdDownloadBusy || state.lastStatus?.sd_transfer?.active)) {
      els.cncFilesStatus.textContent = `Error: ${err.message}`;
    }
    els.cncFilesList.innerHTML = `<div class="error-banner">${escapeHtml(err.message)}</div>`;
  } finally {
    state.cncFilesLoading = false;
    if (state.lastStatus) {
      renderTopPillsAndConnection(state.lastStatus);
    }
  }
}

function sleepMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isTransientNetworkError(err) {
  if (!err || err.isServerError || err.httpStatus) {
    return false;
  }
  if (err instanceof TypeError || err.name === "TypeError") {
    return true;
  }
  const msg = String(err.message || "");
  return /failed to fetch|networkerror|load failed|network request failed/i.test(msg);
}

function isSdTargetLoadedInStatus(statusPayload, pathOrName, requireSelected = true) {
  const want = baseFilename(pathOrName).toLowerCase();
  if (!want || !statusPayload || typeof statusPayload !== "object") {
    return false;
  }
  const job = statusPayload.job || {};
  if (job.loaded && baseFilename(job.filename).toLowerCase() === want) {
    return true;
  }
  if (!requireSelected) {
    const regJobs = Array.isArray(statusPayload.available_jobs)
      ? statusPayload.available_jobs
      : Array.isArray(statusPayload.registered_jobs)
        ? statusPayload.registered_jobs
        : [];
    if (regJobs.some((j) => baseFilename(j.filename).toLowerCase() === want)) {
      return true;
    }
  }
  return false;
}

async function waitForActiveServerSdTransfer(initialStatus) {
  let latest = initialStatus;
  let transientErrors = 0;
  for (let i = 0; i < 180 && latest?.sd_transfer?.active; i++) {
    await sleepMs(SD_CLIENT_RETRY_DELAY_MS);
    try {
      latest = await apiGetStatus();
      transientErrors = 0;
      ingestStatus(latest);
    } catch (pollErr) {
      transientErrors += 1;
      if (!isTransientNetworkError(pollErr) || transientErrors >= 4) {
        break;
      }
    }
  }
  return latest;
}

async function downloadSdFileIntoMonitor(pathOrName, { select = true, saveLocally = false } = {}) {
  if (!pathOrName || state.sdDownloadBusy) return;
  const wasAlreadyLoadedBefore = isSdTargetLoadedInStatus(state.lastStatus, pathOrName, select);
  state.sdDownloadBusy = true;
  state.sdDownloadFilename = baseFilename(pathOrName);
  const initLabel = state.sdDownloadFilename
    ? `⏳ Preparing ${state.sdDownloadFilename} on CNC…`
    : "⏳ Downloading from CNC…";
  if (els.btnLoadActiveSdJob) {
    els.btnLoadActiveSdJob.disabled = true;
    els.btnLoadActiveSdJob.textContent = initLabel;
  }
  if (els.cncFilesPanel && !els.cncFilesPanel.hidden && els.cncFilesStatus) {
    els.cncFilesStatus.textContent = initLabel;
  }
  if (state.pollTimerId !== null) {
    scheduleNextPoll(900);
  }

  try {
    let resp = null;
    try {
      resp = await apiPostJson("/api/monitor/sd-download", {
        path: pathOrName,
        select,
      });
    } catch (firstErr) {
      if (!isTransientNetworkError(firstErr)) {
        throw firstErr;
      }
      await sleepMs(SD_CLIENT_RETRY_DELAY_MS);
      let recoveredStatus = null;
      let sawServerTransferActive = false;
      try {
        recoveredStatus = await apiGetStatus();
        ingestStatus(recoveredStatus);
        if (recoveredStatus?.sd_transfer?.active) {
          sawServerTransferActive = true;
          recoveredStatus = await waitForActiveServerSdTransfer(recoveredStatus);
        }
      } catch (_) {
        recoveredStatus = null;
      }

      if (
        recoveredStatus &&
        !recoveredStatus?.sd_transfer?.active &&
        (!wasAlreadyLoadedBefore || sawServerTransferActive) &&
        isSdTargetLoadedInStatus(recoveredStatus, pathOrName, select)
      ) {
        const cleanBase = baseFilename(pathOrName);
        resp = {
          ok: true,
          filename: cleanBase,
          download_url: `/api/monitor/jobs/${encodeURIComponent(cleanBase)}/raw`,
          status: recoveredStatus,
        };
      } else {
        resp = await apiPostJson("/api/monitor/sd-download", {
          path: pathOrName,
          select,
        });
      }
    }

    state.sdDownloadBusy = false;
    state.sdDownloadFilename = "";

    if (resp.connection || resp.machine) {
      ingestStatus(resp);
    } else if (resp.status) {
      ingestStatus(resp.status);
    } else {
      await pollLoopStep();
    }

    if (els.cncFilesPanel && !els.cncFilesPanel.hidden) {
      await fetchAndRenderCncFiles(true);
    }

    if (saveLocally) {
      const targetName = resp.filename || baseFilename(pathOrName);
      triggerBrowserNcDownload(targetName, resp.download_url || null);
    }
  } catch (err) {
    state.sdDownloadBusy = false;
    state.sdDownloadFilename = "";
    state.wasSdTransferActive = false;
    if (typeof alert === "function") {
      alert(`CNC file download failed: ${err.message}`);
    }
    if (els.cncFilesPanel && !els.cncFilesPanel.hidden && els.cncFilesStatus) {
      els.cncFilesStatus.textContent = `Download failed: ${err.message}`;
    }
  } finally {
    state.sdDownloadBusy = false;
    state.sdDownloadFilename = "";
    if (!state.lastStatus?.sd_transfer?.active && els.btnLoadActiveSdJob) {
      els.btnLoadActiveSdJob.textContent = "⬇ Load Active Job from CNC";
      els.btnLoadActiveSdJob.disabled = false;
    }
    if (state.pollTimerId !== null) {
      scheduleNextPoll();
    }
  }
}

// ----------------------------------------------------------------------------
// Local File Upload & Companion Modal Helpers
// ----------------------------------------------------------------------------
async function handleLoadNcFile(file) {
  if (!file) return;
  try {
    els.loadedJobTitle.textContent = `Loading ${stripNcExt(file.name) || file.name}…`;
    const content = await file.text();
    const updated = await apiPostJson("/api/monitor/load-nc", {
      filename: file.name,
      content,
      source: "upload",
    });
    ingestStatus(updated);
  } catch (err) {
    alert(`Failed to parse .NC file: ${err.message}`);
  }
}

function setEinkView(viewName) {
  state.einkView = VALID_EINK_VIEWS.includes(viewName) ? viewName : "overview";
  document.querySelectorAll("[data-eink-view]").forEach((btn) => {
    const isActive = btn.dataset.einkView === state.einkView;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-selected", isActive ? "true" : "false");
  });
  if (els.btnEinkTogglePos) {
    els.btnEinkTogglePos.hidden = state.einkView !== "preview";
    els.btnEinkTogglePos.textContent = state.einkShowPos ? "⊕ XY Crosshair: ON" : "⊕ XY Crosshair: OFF";
    els.btnEinkTogglePos.classList.toggle("btn-toggle-active", state.einkShowPos);
  }
  if (els.btnEinkSleepFmt) {
    els.btnEinkSleepFmt.hidden = state.einkView !== "sleep";
    els.btnEinkSleepFmt.textContent = `🕒 Clock: ${state.sleepFmt}`;
    els.btnEinkSleepFmt.classList.toggle("btn-toggle-active", state.sleepFmt === "24h");
  }
  refreshEinkPreview();
}

function refreshEinkPreview() {
  state.lastEinkRefreshMs = performance.now();
  if (state.einkView === "sleep") {
    const fmt = encodeURIComponent(state.sleepFmt || "12h");
    els.einkPreviewImg.src = `/api/monitor/sleep.png?fmt=${fmt}&_t=${Date.now()}`;
    if (els.einkActiveEndpointLabel) {
      els.einkActiveEndpointLabel.textContent = `/api/monitor/sleep.png?fmt=${fmt}`;
    }
    if (els.einkBufferMetaText) {
      els.einkBufferMetaText.innerHTML =
        '48,062-byte 1-bit BMP synced on <code>sleep.enter</code> via <code>/api/monitor/sleep.bmp</code>';
    }
    if (els.linkDownloadEink) {
      els.linkDownloadEink.href = `/api/monitor/sleep.png?fmt=${fmt}`;
      els.linkDownloadEink.download = `z1_monitor_sleep_${fmt}_800x480.png`;
    }
    return;
  }

  const v = encodeURIComponent(state.einkView || "overview");
  const posParam = state.einkView === "preview" && state.einkShowPos ? "&show_pos=1" : "";
  els.einkPreviewImg.src = `/api/monitor/eink.png?view=${v}${posParam}&t=${Date.now()}`;
  if (els.einkActiveEndpointLabel) {
    els.einkActiveEndpointLabel.textContent = `/api/monitor/eink.png?view=${v}${posParam}`;
  }
  if (els.einkBufferMetaText) {
    els.einkBufferMetaText.innerHTML =
      '48,000-byte raw <code>SSD1677</code> buffer at <code>/api/monitor/eink.bin</code>';
  }
  if (els.linkDownloadEink) {
    els.linkDownloadEink.href = `/api/monitor/eink.png?view=${v}${posParam}`;
    els.linkDownloadEink.download = `z1_monitor_eink_${state.einkView}_800x480.png`;
  }
}

function openCompanionModal() {
  state.einkModalOpen = true;
  els.companionModal.hidden = false;
  state.xteinkBaselineEspPorts = null;
  state.xteinkSessionArrivedPort = null;
  setEinkView(state.einkView);
  syncXteinkInstallerUi();
  refreshAuthorizedWebSerialPorts().finally(() => {
    renderXteinkPortHelper();
  });
  fetchXteinkFirmwareInfo().catch(() => {});
  startXteinkUsbPortPolling();
}

function closeCompanionModal() {
  state.einkModalOpen = false;
  els.companionModal.hidden = true;
  stopXteinkUsbPortPolling();
}

// ----------------------------------------------------------------------------
// Xteink Dual-Boot WebSerial USB Flasher, Smart Port Helper & MicroSD Bundle
// ----------------------------------------------------------------------------
const XTEINK_PARTITION_TABLE_OFFSET = 0x8000;
const XTEINK_PARTITION_TABLE_SIZE = 0x1000;
const XTEINK_PARTITION_TABLE_MAX_BYTES = 0xC00;
const XTEINK_NVS_OFFSET = 0x9000;
const XTEINK_OTADATA_OFFSET = 0xE000;
const XTEINK_OTADATA_SIZE = 0x2000;
const XTEINK_OTADATA_SECTOR_SIZE = 0x1000;
const XTEINK_OTA_0_OFFSET = 0x10000;
const XTEINK_OTA_0_SIZE = 0x640000;
const XTEINK_OTA_1_OFFSET = 0x650000;
const XTEINK_OTA_1_SIZE = 0x640000;
const XTEINK_SPIFFS_OFFSET = 0xC90000;
const XTEINK_SPIFFS_SIZE = 0x360000;
const XTEINK_COREDUMP_OFFSET = 0xFF0000;
const XTEINK_COREDUMP_SIZE = 0x10000;
const XTEINK_MAX_APP_IMAGE_BYTES = 0xF00000;
const XTEINK_ESP_IMAGE_MAGIC = 0xE9;
const XTEINK_ESP_APP_DESC_MAGIC = 0xABCD5432;
const XTEINK_SLOT_PROBE_BYTES = 4096;
const XTEINK_VERIFY_READBACK_BYTES = 512;
const XTEINK_OTA_IMG_VALID = 0x00000002;
const XTEINK_OTA_IMG_INVALID = 0x00000003;
const XTEINK_OTA_IMG_ABORTED = 0x00000004;
const XTEINK_USB_POLL_MS = 2000;

const XTEINK_USB_SERIAL_FILTERS = [
  { usbVendorId: 0x303A }, // Espressif native USB-Serial/JTAG & TinyUSB (X4 Pro, X4C, X4)
  { usbVendorId: 0x1A86 }, // QinHeng CH340 / CH343 / CH9102
  { usbVendorId: 0x10C4 }, // Silicon Labs CP210x
  { usbVendorId: 0x0403 }, // FTDI
];

const XTEINK_BOARD_META = {
  x4pro: {
    board: "x4pro",
    name: "Xteink X4 Pro (ESP32-S3 Touch)",
    chipFamily: "ESP32-S3",
    chipId: 9,
    filename: "z1_cnc_monitor_x4pro.bin",
    crosspointFilename: "crosspoint_dualboot_x4pro.bin",
    pioEnv: "x4pro-gh_release",
    boardTag: "CROSSPOINT-BOARD-V1:x4pro;",
  },
  x4c: {
    board: "x4c",
    name: "Xteink X4 Classic (ESP32-S3 Buttons)",
    chipFamily: "ESP32-S3",
    chipId: 9,
    filename: "z1_cnc_monitor_x4c.bin",
    crosspointFilename: "crosspoint_dualboot_x4c.bin",
    pioEnv: "x4c-gh_release",
    boardTag: "CROSSPOINT-BOARD-V1:x4c;",
  },
  x4: {
    board: "x4",
    name: "Xteink X4 / X3 (ESP32-C3)",
    chipFamily: "ESP32-C3",
    chipId: 5,
    filename: "z1_cnc_monitor_x4.bin",
    crosspointFilename: "crosspoint_dualboot_x4.bin",
    pioEnv: "gh_release",
    boardTag: "CROSSPOINT-BOARD-V1:x4;",
  },
};

let _crc32LeTable = null;
let _cachedEsptoolPromise = null;

function queryRole(role) {
  if (typeof document === "undefined" || !document || typeof document.querySelector !== "function") {
    return null;
  }
  return document.querySelector(`[data-role="${role}"]`);
}

function getCrc32LeTable() {
  if (_crc32LeTable) return _crc32LeTable;
  const tbl = typeof Uint32Array !== "undefined" ? new Uint32Array(256) : new Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let bit = 0; bit < 8; bit++) {
      c = c & 1 ? (0xEDB88320 ^ (c >>> 1)) >>> 0 : c >>> 1;
    }
    tbl[i] = c >>> 0;
  }
  _crc32LeTable = tbl;
  return tbl;
}

function computeEspOtaSelectCrc(otaSeq) {
  // Exact match for ESP-IDF bootloader_common_ota_select_crc -> esp_rom_crc32_le(0xFFFFFFFF, &seq, 4)
  // Initial state is ~0xFFFFFFFF === 0x00000000, finalized with bitwise NOT (~crc >>> 0).
  const tbl = getCrc32LeTable();
  const s = Number(otaSeq) >>> 0;
  const b0 = s & 0xFF;
  const b1 = (s >>> 8) & 0xFF;
  const b2 = (s >>> 16) & 0xFF;
  const b3 = (s >>> 24) & 0xFF;
  let crc = 0;
  crc = (tbl[(crc ^ b0) & 0xFF] ^ (crc >>> 8)) >>> 0;
  crc = (tbl[(crc ^ b1) & 0xFF] ^ (crc >>> 8)) >>> 0;
  crc = (tbl[(crc ^ b2) & 0xFF] ^ (crc >>> 8)) >>> 0;
  crc = (tbl[(crc ^ b3) & 0xFF] ^ (crc >>> 8)) >>> 0;
  return (~crc) >>> 0;
}

function readU32LE(buf, offset) {
  return (
    ((buf[offset] & 0xFF) |
      ((buf[offset + 1] & 0xFF) << 8) |
      ((buf[offset + 2] & 0xFF) << 16) |
      ((buf[offset + 3] & 0xFF) << 24)) >>>
    0
  );
}

function writeU32LE(buf, offset, val) {
  const v = Number(val) >>> 0;
  buf[offset] = v & 0xFF;
  buf[offset + 1] = (v >>> 8) & 0xFF;
  buf[offset + 2] = (v >>> 16) & 0xFF;
  buf[offset + 3] = (v >>> 24) & 0xFF;
}

function parseOtadataSelectEntry(buf, offset = 0) {
  if (!buf || buf.length < offset + 32) {
    return { valid: false, otaSeq: 0xFFFFFFFF, otaState: 0xFFFFFFFF, crc: 0xFFFFFFFF, slot: null };
  }
  const otaSeq = readU32LE(buf, offset);
  const otaState = readU32LE(buf, offset + 24);
  const crc = readU32LE(buf, offset + 28);
  const expectedCrc = computeEspOtaSelectCrc(otaSeq);
  const valid =
    otaSeq !== 0xFFFFFFFF &&
    otaState !== XTEINK_OTA_IMG_INVALID &&
    otaState !== XTEINK_OTA_IMG_ABORTED &&
    crc === expectedCrc;
  const slotIdx = valid && otaSeq >= 1 ? (otaSeq - 1) % 2 : null;
  return {
    valid,
    otaSeq,
    otaState,
    crc,
    expectedCrc,
    slot: slotIdx !== null ? `ota_${slotIdx}` : null,
  };
}

function getActiveOtadataSlotInfo(otadataBuf) {
  if (!otadataBuf || otadataBuf.length < XTEINK_OTADATA_SIZE) {
    return { activeSlot: "ota_0", curSeq: 0, writeOffset: 0, s0: null, s1: null };
  }
  const s0 = parseOtadataSelectEntry(otadataBuf, 0);
  const s1 = parseOtadataSelectEntry(otadataBuf, XTEINK_OTADATA_SECTOR_SIZE);
  if (s0.valid && s1.valid) {
    if (s0.otaSeq >= s1.otaSeq) {
      return { activeSlot: s0.slot || "ota_0", curSeq: s0.otaSeq, writeOffset: XTEINK_OTADATA_SECTOR_SIZE, s0, s1 };
    }
    return { activeSlot: s1.slot || "ota_0", curSeq: s1.otaSeq, writeOffset: 0, s0, s1 };
  }
  if (s0.valid) {
    return { activeSlot: s0.slot || "ota_0", curSeq: s0.otaSeq, writeOffset: XTEINK_OTADATA_SECTOR_SIZE, s0, s1 };
  }
  if (s1.valid) {
    return { activeSlot: s1.slot || "ota_0", curSeq: s1.otaSeq, writeOffset: 0, s0, s1 };
  }
  return { activeSlot: "ota_0", curSeq: 0, writeOffset: 0, s0, s1 };
}

function buildNextOtadataBytes(targetSlot = "ota_1", existingOtadata = null) {
  const destIdx = targetSlot === "ota_0" ? 0 : 1;
  const out = new Uint8Array(XTEINK_OTADATA_SIZE);
  out.fill(0xFF);

  let writeOffset = 0;
  let nextSeq = destIdx === 1 ? 2 : 1;

  if (existingOtadata && existingOtadata.length >= XTEINK_OTADATA_SIZE) {
    out.set(existingOtadata.subarray(0, XTEINK_OTADATA_SIZE), 0);
    const info = getActiveOtadataSlotInfo(out);
    writeOffset = info.writeOffset;
    if (info.curSeq > 0) {
      nextSeq = info.curSeq + 1;
      if ((nextSeq - 1) % 2 !== destIdx) {
        nextSeq += 1;
      }
    }
    out.fill(0xFF, writeOffset, writeOffset + XTEINK_OTADATA_SECTOR_SIZE);
  }

  writeU32LE(out, writeOffset, nextSeq);
  // seq_label[20] at writeOffset + 4..24 remains 0xFF
  writeU32LE(out, writeOffset + 24, XTEINK_OTA_IMG_VALID);
  writeU32LE(out, writeOffset + 28, computeEspOtaSelectCrc(nextSeq));
  return out;
}

function bytesContainAscii(bytes, asciiNeedle) {
  if (!bytes || !asciiNeedle) return false;
  const nLen = asciiNeedle.length;
  if (bytes.length < nLen) return false;
  const first = asciiNeedle.charCodeAt(0);
  const limit = bytes.length - nLen;
  for (let i = 0; i <= limit; i++) {
    if (bytes[i] !== first) continue;
    let match = true;
    for (let j = 1; j < nLen; j++) {
      if (bytes[i + j] !== asciiNeedle.charCodeAt(j)) {
        match = false;
        break;
      }
    }
    if (match) return true;
  }
  return false;
}

function normalizeDetectedChipFamily(rawChipName) {
  const up = String(rawChipName || "").trim().toUpperCase();
  if (up.startsWith("ESP32-S3") || up.startsWith("ESP32S3")) return "ESP32-S3";
  if (up.startsWith("ESP32-C3") || up.startsWith("ESP32C3")) return "ESP32-C3";
  if (up.startsWith("ESP32-S2") || up.startsWith("ESP32S2")) return "ESP32-S2";
  if (up.startsWith("ESP32-C6") || up.startsWith("ESP32C6")) return "ESP32-C6";
  if (up.startsWith("ESP32")) return "ESP32";
  return up || "UNKNOWN";
}

function readEspImageHeaderChipId(bytes) {
  if (!bytes || bytes.length < 16) return null;
  return ((bytes[12] & 0xFF) | ((bytes[13] & 0xFF) << 8)) >>> 0;
}

const _SHA256_K = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

function computeSha256Hex(bytes) {
  // Pure-JS FIPS 180-4 SHA-256 (works identically on HTTP, HTTPS, and Node VM contexts)
  const msg = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes || 0);
  const msgLen = msg.length;
  const bitHi = Math.floor((msgLen * 8) / 0x100000000) >>> 0;
  const bitLo = ((msgLen * 8) >>> 0);
  const padLen = ((msgLen + 9 + 63) & ~63);
  const padded = new Uint8Array(padLen);
  padded.set(msg, 0);
  padded[msgLen] = 0x80;
  padded[padLen - 8] = (bitHi >>> 24) & 0xFF;
  padded[padLen - 7] = (bitHi >>> 16) & 0xFF;
  padded[padLen - 6] = (bitHi >>> 8) & 0xFF;
  padded[padLen - 5] = bitHi & 0xFF;
  padded[padLen - 4] = (bitLo >>> 24) & 0xFF;
  padded[padLen - 3] = (bitLo >>> 16) & 0xFF;
  padded[padLen - 2] = (bitLo >>> 8) & 0xFF;
  padded[padLen - 1] = bitLo & 0xFF;

  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;
  const w = typeof Uint32Array !== "undefined" ? new Uint32Array(64) : new Array(64);

  for (let off = 0; off < padLen; off += 64) {
    for (let i = 0; i < 16; i++) {
      const p = off + i * 4;
      w[i] =
        (((padded[p] << 24) | (padded[p + 1] << 16) | (padded[p + 2] << 8) | padded[p + 3]) >>> 0);
    }
    for (let i = 16; i < 64; i++) {
      const x = w[i - 15];
      const s0 = (((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3)) >>> 0;
      const y = w[i - 2];
      const s1 = (((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10)) >>> 0;
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }

    let a = h0;
    let b = h1;
    let c = h2;
    let d = h3;
    let e = h4;
    let f = h5;
    let g = h6;
    let h = h7;

    for (let i = 0; i < 64; i++) {
      const S1 = (((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7))) >>> 0;
      const ch = ((e & f) ^ (~e & g)) >>> 0;
      const temp1 = (h + S1 + ch + _SHA256_K[i] + w[i]) >>> 0;
      const S0 = (((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10))) >>> 0;
      const maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0;
      const temp2 = (S0 + maj) >>> 0;

      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }

    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }

  const words = [h0, h1, h2, h3, h4, h5, h6, h7];
  return words.map((v) => (v >>> 0).toString(16).padStart(8, "0")).join("");
}

function readNullTermAscii(buf, offset, maxLen) {
  if (!buf || offset < 0 || offset >= buf.length || maxLen <= 0) return "";
  const end = Math.min(buf.length, offset + maxLen);
  let out = "";
  for (let i = offset; i < end; i++) {
    const c = buf[i];
    if (c === 0 || c === 0xFF) break;
    if (c >= 0x20 && c <= 0x7E) {
      out += String.fromCharCode(c);
    }
  }
  return out.trim();
}

function extractAsciiMarkerSuffix(buf, prefix) {
  if (!buf || !prefix || buf.length <= prefix.length) return "";
  const pLen = prefix.length;
  const first = prefix.charCodeAt(0);
  const limit = buf.length - pLen;
  for (let i = 0; i <= limit; i++) {
    if (buf[i] !== first) continue;
    let ok = true;
    for (let j = 1; j < pLen; j++) {
      if (buf[i + j] !== prefix.charCodeAt(j)) {
        ok = false;
        break;
      }
    }
    if (ok) {
      return readNullTermAscii(buf, i + pLen, 24);
    }
  }
  return "";
}

function inspectXteinkSlotSlice(buf) {
  // Inspects a 4 KiB flash slice starting at 0x10000 (ota_0) or 0x650000 (ota_1):
  //   - Byte 0x00: ESP image magic (0xE9), Byte 0x0C: chip_id (uint16 LE)
  //   - Byte 0x20: esp_app_desc_t (magic 0xABCD5432, version[32] @ 0x30, project_name[32] @ 0x50)
  //   - Byte 0x120..0xFFF: initial .rodata strings ("z1_monitor.json" / "monitor/eink.bin" / "Makera Z1"
  //     are present in the first 3.1 KiB on all 3 x4pro/x4c/x4 Z1 Monitor builds, even when
  //     PioArduino ESP32-S3 sets esp_app_desc_t.project_name to "arduino-lib-builder"!)
  const hasValidMagic = Boolean(buf && buf.length >= 16 && buf[0] === XTEINK_ESP_IMAGE_MAGIC);
  const chipId = hasValidMagic ? readEspImageHeaderChipId(buf) : null;
  const hasAppDesc = Boolean(
    hasValidMagic && buf.length >= 0x70 && readU32LE(buf, 0x20) === XTEINK_ESP_APP_DESC_MAGIC
  );
  const version = hasAppDesc ? readNullTermAscii(buf, 0x30, 32) : "";
  const projectName = hasAppDesc ? readNullTermAscii(buf, 0x50, 32) : "";
  const idfVer = hasAppDesc && buf.length >= 0xB0 ? readNullTermAscii(buf, 0x90, 32) : "";

  if (!hasValidMagic) {
    return {
      hasValidMagic: false,
      chipId: null,
      hasAppDesc: false,
      projectName: "",
      version: "",
      idfVer: "",
      crosspointVersion: "",
      kind: "empty",
      label: "empty",
    };
  }

  const isZ1Monitor =
    /z1[-_\s]*cnc|z1[-_\s]*monitor|xteink_firmware/i.test(projectName) ||
    bytesContainAscii(buf, "z1_monitor") ||
    bytesContainAscii(buf, "monitor/eink.bin") ||
    bytesContainAscii(buf, "Makera Z1");

  if (isZ1Monitor) {
    return {
      hasValidMagic: true,
      chipId,
      hasAppDesc,
      projectName,
      version,
      idfVer,
      crosspointVersion: "",
      kind: "z1_monitor",
      label: "Z1 CNC Monitor",
    };
  }

  const cpVer =
    extractAsciiMarkerSuffix(buf, "CrossPoint version: ") ||
    extractAsciiMarkerSuffix(buf, "CrossPoint-ESP32-") ||
    (/^\d+\.\d+/.test(version) ? version : "");

  let label = "CrossPoint Reader";
  if (cpVer) {
    label = `CrossPoint ${cpVer}`;
  } else if (projectName && projectName !== "arduino-lib-builder") {
    label = version ? `${projectName} (${version})` : projectName;
  } else if (version) {
    label = `CrossPoint Reader (${version})`;
  }

  return {
    hasValidMagic: true,
    chipId,
    hasAppDesc,
    projectName,
    version,
    idfVer,
    crosspointVersion: cpVer,
    kind: "crosspoint",
    label,
  };
}

function formatHexAddr(addr) {
  return `0x${(Number(addr) >>> 0).toString(16).toUpperCase()}`;
}

function bytesEqual(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

function rangesOverlap(startA, lenA, startB, lenB) {
  return lenA > 0 && lenB > 0 && startA < startB + lenB && startA + lenA > startB;
}

function parseEspPartitionTable(bytes) {
  // Parses a live 4 KiB ESP-IDF binary partition table read from flash @ 0x8000:
  //   - 32-byte little-endian records (0..0xC00, max 96 entries)
  //   - 0xAA 0x50 = esp_partition_info_t magic
  //   - 0xEB 0xEB = MD5 checksum row
  //   - 0xFF * 32 = end-of-table terminator
  if (!bytes || bytes.length < 32) {
    return {
      valid: false,
      empty: true,
      corrupt: false,
      corruptOffset: null,
      hasMd5: false,
      md5Offset: null,
      entries: [],
      otadata: null,
      ota_0: null,
      ota_1: null,
      ota0: null,
      ota1: null,
      extraOtaApps: [],
      factoryApps: [],
      dataPartitions: [],
      protectedPartitions: [],
    };
  }

  const limit = Math.min(bytes.length, XTEINK_PARTITION_TABLE_MAX_BYTES);
  const entries = [];
  let hasMd5 = false;
  let md5Offset = null;
  let corrupt = false;
  let corruptOffset = null;

  for (let pos = 0; pos + 32 <= limit; pos += 32) {
    let allFf = true;
    for (let k = 0; k < 32; k++) {
      if (bytes[pos + k] !== 0xFF) {
        allFf = false;
        break;
      }
    }
    if (allFf) break;

    const m0 = bytes[pos];
    const m1 = bytes[pos + 1];
    if (m0 === 0xEB && m1 === 0xEB) {
      hasMd5 = true;
      md5Offset = pos;
      continue;
    }

    if (m0 !== 0xAA || m1 !== 0x50) {
      corrupt = true;
      corruptOffset = pos;
      break;
    }

    const type = bytes[pos + 2] & 0xFF;
    const subtype = bytes[pos + 3] & 0xFF;
    const offset = readU32LE(bytes, pos + 4);
    const size = readU32LE(bytes, pos + 8);
    const label = readNullTermAscii(bytes, pos + 12, 16);
    const flags = readU32LE(bytes, pos + 28);
    entries.push({
      type,
      subtype,
      offset,
      size,
      end: offset + size,
      label: label || `type_${type.toString(16)}_${subtype.toString(16)}`,
      flags,
    });
  }

  const otadata = entries.find((e) => e.type === 0x01 && e.subtype === 0x00) || null;
  const ota0 = entries.find((e) => e.type === 0x00 && e.subtype === 0x10) || null;
  const ota1 = entries.find((e) => e.type === 0x00 && e.subtype === 0x11) || null;
  const extraOtaApps = entries.filter(
    (e) => e.type === 0x00 && e.subtype >= 0x12 && e.subtype <= 0x1F
  );
  const factoryApps = entries.filter((e) => e.type === 0x00 && e.subtype === 0x00);
  const dataPartitions = entries.filter(
    (e) => e.type !== 0x00 && !(e.type === 0x01 && e.subtype === 0x00)
  );
  const protectedPartitions = entries.filter(
    (e) => e !== otadata && e !== ota0 && e !== ota1
  );

  return {
    valid: entries.length > 0 && !corrupt,
    empty: entries.length === 0 && !corrupt,
    corrupt,
    corruptOffset,
    hasMd5,
    md5Offset,
    entries,
    otadata,
    ota_0: ota0,
    ota_1: ota1,
    ota0,
    ota1,
    extraOtaApps,
    factoryApps,
    dataPartitions,
    protectedPartitions,
  };
}

function getDefaultXteinkPartitionLayout() {
  return {
    source: "default",
    otadata: {
      type: 0x01,
      subtype: 0x00,
      label: "otadata",
      offset: XTEINK_OTADATA_OFFSET,
      size: XTEINK_OTADATA_SIZE,
    },
    ota0: {
      type: 0x00,
      subtype: 0x10,
      label: "ota_0",
      offset: XTEINK_OTA_0_OFFSET,
      size: XTEINK_OTA_0_SIZE,
    },
    ota1: {
      type: 0x00,
      subtype: 0x11,
      label: "ota_1",
      offset: XTEINK_OTA_1_OFFSET,
      size: XTEINK_OTA_1_SIZE,
    },
    protectedPartitions: [
      { type: 0x01, subtype: 0x02, label: "nvs", offset: XTEINK_NVS_OFFSET, size: 0x5000 },
      { type: 0x01, subtype: 0x82, label: "spiffs", offset: XTEINK_SPIFFS_OFFSET, size: XTEINK_SPIFFS_SIZE },
      { type: 0x01, subtype: 0x03, label: "coredump", offset: XTEINK_COREDUMP_OFFSET, size: XTEINK_COREDUMP_SIZE },
    ],
  };
}

function resolveDeviceDualBootLayout(ptableRaw) {
  const parsed = parseEspPartitionTable(ptableRaw);
  if (parsed.corrupt) {
    throw new Error(
      `Safety block: unrecognized or corrupt ESP partition table @ 0x8000 (invalid record at +${formatHexAddr(parsed.corruptOffset)}) — refusing to guess OTA offsets.`
    );
  }
  if (parsed.empty) {
    return {
      ...getDefaultXteinkPartitionLayout(),
      source: "default_blank_ptable",
      parsed,
    };
  }

  const summary = parsed.entries
    .map((e) => `${e.label}@${formatHexAddr(e.offset)}(${formatBytes(e.size)})`)
    .join(", ");

  const otadata = parsed.otadata;
  if (
    !otadata ||
    otadata.offset < XTEINK_NVS_OFFSET ||
    otadata.offset % XTEINK_OTADATA_SECTOR_SIZE !== 0 ||
    otadata.size < XTEINK_OTADATA_SIZE
  ) {
    throw new Error(
      `Safety block: device partition table @ 0x8000 has missing or invalid otadata partition (found: ${summary}).`
    );
  }

  const ota0 = parsed.ota0;
  if (!ota0 || ota0.offset < 0x10000 || ota0.offset % 0x10000 !== 0 || ota0.size < 0x40000) {
    throw new Error(
      `Safety block: device partition table @ 0x8000 has missing or unaligned ota_0 partition (found: ${summary}).`
    );
  }

  const ota1 = parsed.ota1;
  if (!ota1) {
    throw new Error(
      `Safety block: device partition table @ 0x8000 has no secondary ota_1 slot (found: ${summary}) — dual-boot requires both ota_0 and ota_1 partitions.`
    );
  }
  if (
    ota1.offset % 0x10000 !== 0 ||
    ota1.offset < ota0.offset + ota0.size ||
    ota1.size < 0x40000
  ) {
    throw new Error(
      `Safety block: device partition table @ 0x8000 has invalid ota_1 geometry (${formatHexAddr(ota1.offset)}, size ${formatBytes(ota1.size)}; found: ${summary}).`
    );
  }

  if (parsed.extraOtaApps.length > 0) {
    throw new Error(
      `Safety block: device partition table @ 0x8000 defines >2 OTA app slots (${summary}); 2-slot otadata switching requires exactly ota_0 + ota_1.`
    );
  }

  const writableSlots = [
    { name: "otadata", part: otadata },
    { name: "ota_0", part: ota0 },
    { name: "ota_1", part: ota1 },
  ];
  for (let i = 0; i < writableSlots.length; i++) {
    const a = writableSlots[i];
    if (rangesOverlap(a.part.offset, a.part.size, 0, XTEINK_NVS_OFFSET)) {
      throw new Error(
        `Safety block: partition ${a.name} (${formatHexAddr(a.part.offset)}) overlaps bootloader/partition table region.`
      );
    }
    for (let j = i + 1; j < writableSlots.length; j++) {
      const b = writableSlots[j];
      if (rangesOverlap(a.part.offset, a.part.size, b.part.offset, b.part.size)) {
        throw new Error(
          `Safety block: partition ${a.name} overlaps ${b.name} in 0x8000 partition table.`
        );
      }
    }
    for (const prot of parsed.protectedPartitions) {
      if (rangesOverlap(a.part.offset, a.part.size, prot.offset, prot.size)) {
        throw new Error(
          `Safety block: partition ${a.name} overlaps protected partition ${prot.label} (${formatHexAddr(prot.offset)}) in 0x8000 table.`
        );
      }
    }
  }

  return {
    source: "device_ptable",
    otadata,
    ota0,
    ota1,
    protectedPartitions: parsed.protectedPartitions,
    entries: parsed.entries,
    parsed,
  };
}

function formatDevicePartitionLayoutLog(layout) {
  const fsParts = (layout.protectedPartitions || []).filter(
    (p) =>
      p.type === 0x01 &&
      (p.subtype === 0x82 || p.subtype === 0x83 || p.subtype === 0x81 || /spiffs|littlefs|fat/i.test(p.label))
  );
  const fsSuffix = fsParts
    .map((p) => `, ${p.label}=${formatHexAddr(p.offset)} (${formatBytes(p.size)})`)
    .join("");
  return (
    `Device partition table @ 0x8000: ` +
    `ota_0=${formatHexAddr(layout.ota0.offset)} (${formatBytes(layout.ota0.size)}), ` +
    `ota_1=${formatHexAddr(layout.ota1.offset)} (${formatBytes(layout.ota1.size)}), ` +
    `otadata=${formatHexAddr(layout.otadata.offset)}${fsSuffix}`
  );
}

function chooseSingleSlotZ1Target(otadataInfo, ota0Info, ota1Info, partitionLayout = null) {
  // Decides where to write Z1 CNC Monitor when Dual-Boot CrossPoint checkbox is UNCHECKED:
  //   1. If either slot already holds Z1 CNC Monitor (and the other holds CrossPoint), update Z1 Monitor in place!
  //   2. Otherwise, NEVER overwrite the user's currently active CrossPoint slot (which is ota_1 on devices
  //      that Shipped/OTA-updated into ota_1!). Write Z1 Monitor into the INACTIVE slot!
  const layout = partitionLayout || getDefaultXteinkPartitionLayout();
  const ota0Addr = layout.ota0.offset;
  const ota1Addr = layout.ota1.offset;
  const activeSlotRaw = otadataInfo?.activeSlot === "ota_1" ? "ota_1" : "ota_0";
  const o0 = ota0Info || { hasValidMagic: false, kind: "empty", label: "empty" };
  const o1 = ota1Info || { hasValidMagic: false, kind: "empty", label: "empty" };

  if (o1.kind === "z1_monitor" && o0.kind !== "z1_monitor") {
    return {
      targetSlot: "ota_1",
      targetAddr: ota1Addr,
      preservedSlot: "ota_0",
      preservedAddr: ota0Addr,
      preservedInfo: o0,
      reason: "updating_existing_z1_slot",
    };
  }
  if (o0.kind === "z1_monitor" && o1.kind !== "z1_monitor") {
    return {
      targetSlot: "ota_0",
      targetAddr: ota0Addr,
      preservedSlot: "ota_1",
      preservedAddr: ota1Addr,
      preservedInfo: o1,
      reason: "updating_existing_z1_slot",
    };
  }

  let effectiveActiveSlot = activeSlotRaw;
  if (effectiveActiveSlot === "ota_1" && !o1.hasValidMagic && o0.hasValidMagic) {
    effectiveActiveSlot = "ota_0";
  } else if (effectiveActiveSlot === "ota_0" && !o0.hasValidMagic && o1.hasValidMagic) {
    effectiveActiveSlot = "ota_1";
  }

  if (effectiveActiveSlot === "ota_1" && o1.hasValidMagic) {
    return {
      targetSlot: "ota_0",
      targetAddr: ota0Addr,
      preservedSlot: "ota_1",
      preservedAddr: ota1Addr,
      preservedInfo: o1,
      reason: "preserving_active_ota1",
    };
  }

  return {
    targetSlot: "ota_1",
    targetAddr: ota1Addr,
    preservedSlot: "ota_0",
    preservedAddr: ota0Addr,
    preservedInfo: o0,
    reason: "preserving_active_ota0",
  };
}

async function readFlashSliceClean(esploader, transport, addr, size) {
  const data = await esploader.readFlash(addr, size);
  // ESP32 stub flasher emits a trailing 16-byte MD5 SLIP frame right after the final readFlash ACK;
  // drain any trailing bytes cleanly so the next readFlash / writeFlash command starts frame-aligned.
  if (esploader?.IS_STUB && transport && typeof transport.drainInput === "function") {
    try {
      await transport.drainInput(25, 120);
    } catch (_) {}
  }
  return data;
}

async function verifyFlashWriteReadback(esploader, transport, addr, expectedBytes, label, opts = {}) {
  const isFullSmallPart = expectedBytes.length <= XTEINK_OTADATA_SIZE;
  const readLen = isFullSmallPart
    ? expectedBytes.length
    : Math.min(expectedBytes.length, XTEINK_VERIFY_READBACK_BYTES);
  const actualSlice = await readFlashSliceClean(esploader, transport, addr, readLen);
  const expectedSlice = expectedBytes.subarray(0, readLen);
  if (!actualSlice || !bytesEqual(actualSlice, expectedSlice)) {
    const actualInfo = inspectXteinkSlotSlice(actualSlice);
    const gotSha = actualSlice ? computeSha256Hex(actualSlice).slice(0, 12) : "empty";
    const expSha = computeSha256Hex(expectedSlice).slice(0, 12);
    throw new Error(
      `On-chip flash verification failed at ${label} (${formatHexAddr(addr)}): ` +
        `read back ${actualInfo.label} (sha256 ${gotSha}…), expected sha256 ${expSha}….`
    );
  }
  if (opts && opts.expectZ1Monitor) {
    const verifiedApp = inspectXteinkSlotSlice(actualSlice);
    if (verifiedApp.kind !== "z1_monitor") {
      throw new Error(
        `On-chip flash verification failed at ${label} (${formatHexAddr(addr)}): ` +
          `read back ${verifiedApp.label} instead of Z1 CNC Monitor.`
      );
    }
  }
  if (opts && opts.expectedActiveSlot) {
    const verifiedOta = getActiveOtadataSlotInfo(actualSlice);
    if (verifiedOta.activeSlot !== opts.expectedActiveSlot) {
      throw new Error(
        `On-chip otadata verification failed at ${formatHexAddr(addr)}: ` +
          `activeSlot is ${verifiedOta.activeSlot}, expected ${opts.expectedActiveSlot}.`
      );
    }
  }
  return actualSlice;
}

function assertSafeDualBootFlashPlan(flashOptions, opts = {}) {
  if (!flashOptions || flashOptions.eraseAll !== false) {
    throw new Error("Safety block: eraseAll must be false to protect CrossPoint and books.");
  }
  const files = Array.isArray(flashOptions.fileArray) ? flashOptions.fileArray : [];
  if (files.length === 0) {
    throw new Error("Safety block: empty flash file list.");
  }
  const layout = (opts && opts.partitionLayout) || getDefaultXteinkPartitionLayout();
  const allowPrimaryCrosspoint = Boolean(opts && opts.allowPrimaryCrosspoint === true);
  const allowPrimarySingleSlot = Boolean(opts && opts.allowPrimarySingleSlot === true);
  const allowedAppAddress =
    opts && opts.allowedAppAddress !== undefined && opts.allowedAppAddress !== null
      ? Number(opts.allowedAppAddress)
      : null;

  for (let idx = 0; idx < files.length; idx++) {
    const item = files[idx];
    const addr = Number(item.address);
    const len = item.data ? item.data.length : 0;

    // Bootloader + 0x8000 partition table (0x0..0x9000) are NEVER writable!
    if (!Number.isFinite(addr) || addr < XTEINK_NVS_OFFSET || len <= 0) {
      throw new Error(
        `Safety block: refusing to write protected bootloader/partition-table offset ${formatHexAddr(addr)}.`
      );
    }

    // Zero overlap with any DATA / factory / coredump / spiffs / NVS partition in the device's 0x8000 table!
    for (const prot of layout.protectedPartitions || []) {
      if (rangesOverlap(addr, len, prot.offset, prot.size) || addr === prot.offset) {
        throw new Error(
          `Safety block: refusing to write flash range ${formatHexAddr(addr)}..${formatHexAddr(addr + len)} overlapping protected partition ${prot.label} (${formatHexAddr(prot.offset)}..${formatHexAddr(prot.offset + prot.size)}).`
        );
      }
    }

    // Zero overlap between entries in the same flash plan
    for (let j = idx + 1; j < files.length; j++) {
      const other = files[j];
      const otherAddr = Number(other.address);
      const otherLen = other.data ? other.data.length : 0;
      if (rangesOverlap(addr, len, otherAddr, otherLen)) {
        throw new Error(
          `Safety block: overlapping flash plan entries at ${formatHexAddr(addr)} and ${formatHexAddr(otherAddr)}.`
        );
      }
    }

    if (addr === layout.ota1.offset) {
      if (allowedAppAddress !== null && addr !== allowedAppAddress) {
        throw new Error(
          `Safety block: refusing to write ota_1 (${formatHexAddr(layout.ota1.offset)}) when preserving active firmware in ota_1.`
        );
      }
      if (len < 256 || len > layout.ota1.size) {
        throw new Error(
          `Safety block: secondary slot image size (${len} B) exceeds ota_1 limit (${layout.ota1.size} B @ ${formatHexAddr(layout.ota1.offset)}).`
        );
      }
      if (item.data[0] !== XTEINK_ESP_IMAGE_MAGIC) {
        throw new Error("Safety block: firmware image does not start with ESP magic 0xE9.");
      }
      if (opts && opts.expectedChipId !== undefined && opts.expectedChipId !== null) {
        const hdrChipId = readEspImageHeaderChipId(item.data);
        if (hdrChipId !== opts.expectedChipId) {
          throw new Error(
            `Safety block: ota_1 image chip_id (${hdrChipId}) does not match expected ${opts.expectedChipId}.`
          );
        }
      }
      if (opts && opts.expectedBoardTag && !bytesContainAscii(item.data, opts.expectedBoardTag)) {
        throw new Error(
          `Safety block: ota_1 image is missing board tag ${opts.expectedBoardTag}.`
        );
      }
    } else if (addr === layout.ota0.offset) {
      if (!allowPrimaryCrosspoint && !allowPrimarySingleSlot) {
        throw new Error(
          `Safety block: refusing to write primary slot ota_0 (${formatHexAddr(layout.ota0.offset)}) unless Dual-Boot CrossPoint or inactive-slot preservation is enabled.`
        );
      }
      if (allowedAppAddress !== null && addr !== allowedAppAddress) {
        throw new Error(
          `Safety block: refusing to write ota_0 (${formatHexAddr(layout.ota0.offset)}) when single-slot target is ${formatHexAddr(allowedAppAddress)}.`
        );
      }
      if (len < 256 || len > layout.ota0.size) {
        throw new Error(
          `Safety block: primary slot image size (${len} B) exceeds ota_0 limit (${layout.ota0.size} B @ ${formatHexAddr(layout.ota0.offset)}).`
        );
      }
      if (item.data[0] !== XTEINK_ESP_IMAGE_MAGIC) {
        throw new Error("Safety block: ota_0 image does not start with ESP magic 0xE9.");
      }
      if (opts && opts.expectedChipId !== undefined && opts.expectedChipId !== null) {
        const hdrChipId = readEspImageHeaderChipId(item.data);
        if (hdrChipId !== opts.expectedChipId) {
          throw new Error(
            `Safety block: ota_0 image chip_id (${hdrChipId}) does not match expected ${opts.expectedChipId}.`
          );
        }
      }
      if (opts && opts.expectedBoardTag && !bytesContainAscii(item.data, opts.expectedBoardTag)) {
        throw new Error(
          `Safety block: ota_0 image is missing board tag ${opts.expectedBoardTag}.`
        );
      }
    } else if (addr === layout.otadata.offset) {
      if (len !== XTEINK_OTADATA_SIZE || len > layout.otadata.size) {
        throw new Error(`Safety block: otadata image must be ${XTEINK_OTADATA_SIZE} bytes (got ${len} B).`);
      }
    } else {
      throw new Error(
        `Safety block: refusing to write flash offset ${formatHexAddr(addr)} (only ota_1 ${formatHexAddr(layout.ota1.offset)}, otadata ${formatHexAddr(layout.otadata.offset)}, and authorized ota_0 ${formatHexAddr(layout.ota0.offset)} are permitted).`
      );
    }
  }
}

function getWebSerialState() {
  const loc = typeof window !== "undefined" && window && window.location ? window.location : {};
  let proto = loc.protocol ? String(loc.protocol).toLowerCase() : "";
  let host = loc.hostname ? String(loc.hostname).trim() : "";
  let port = loc.port ? String(loc.port).trim() : "";
  const origin = loc.origin ? String(loc.origin).trim() : "";
  if ((!proto || !host) && origin) {
    const m = origin.match(/^(https?:)\/\/(\[[^\]]+\]|[^/:?#]+)(?::(\d+))?/i);
    if (m) {
      if (!proto) proto = m[1].toLowerCase();
      if (!host) host = m[2];
      if (!port && m[3]) port = m[3];
    }
  }
  const cleanHost = host.replace(/^\[|\]$/g, "").toLowerCase();
  const isLoopback =
    cleanHost === "localhost" || cleanHost === "127.0.0.1" || cleanHost === "::1";
  const isSecure =
    typeof window !== "undefined" && window && "isSecureContext" in window
      ? Boolean(window.isSecureContext)
      : proto === "https:" || isLoopback;

  const nav =
    typeof navigator !== "undefined" && navigator
      ? navigator
      : typeof window !== "undefined" && window
        ? window.navigator
        : null;
  const hasSerial = Boolean(nav && "serial" in nav && nav.serial && typeof nav.serial.requestPort === "function");

  const httpPort = port || "8421";
  const tlsPort = String(state.xteinkTlsPort || 8443);
  const httpsHost = host
    ? host.includes(":") && !host.startsWith("[")
      ? `[${host}]`
      : host
    : "127.0.0.1";

  return {
    hasSerial,
    isSecure,
    nav,
    localhostUrl: `http://localhost:${httpPort}/monitor`,
    httpsUrl: `https://${httpsHost}:${tlsPort}/monitor`,
  };
}

function getXteinkRequestPortOptions() {
  const showAll = Boolean(queryRole("xteink-chk-show-all-ports")?.checked);
  if (showAll) return undefined;
  return {
    filters: XTEINK_USB_SERIAL_FILTERS.map((f) => ({ usbVendorId: f.usbVendorId })),
  };
}

async function refreshAuthorizedWebSerialPorts() {
  const ws = getWebSerialState();
  if (!ws.hasSerial || typeof ws.nav?.serial?.getPorts !== "function") {
    state.xteinkAuthorizedPorts = [];
    return [];
  }
  try {
    const ports = await ws.nav.serial.getPorts();
    const list = Array.isArray(ports) ? ports : [];
    const espFiltered = list.filter((p) => {
      const info = typeof p?.getInfo === "function" ? p.getInfo() : null;
      if (!info || info.usbVendorId === undefined) return true;
      return XTEINK_USB_SERIAL_FILTERS.some((f) => f.usbVendorId === info.usbVendorId);
    });
    state.xteinkAuthorizedPorts = espFiltered;
    return espFiltered;
  } catch (_) {
    state.xteinkAuthorizedPorts = [];
    return [];
  }
}

function getReusableAuthorizedPort() {
  if (state.xteinkForcePortPicker) return null;
  if (state.xteinkExplicitPortChosen) return state.xteinkExplicitPortChosen;
  const authList = Array.isArray(state.xteinkAuthorizedPorts) ? state.xteinkAuthorizedPorts : [];
  if (authList.length !== 1) return null;
  const usbInfo = state.xteinkUsbPortsInfo;
  if (usbInfo) {
    if (usbInfo.multiple_espressif) return null;
    const espPorts = (Array.isArray(usbInfo.ports) ? usbInfo.ports : []).filter((p) => p && p.is_espressif);
    if (espPorts.length !== 1) return null;
  }
  return authList[0];
}

async function selectXteinkWebSerialPort(ws) {
  const reusable = getReusableAuthorizedPort();
  if (reusable) {
    return reusable;
  }
  const opts = getXteinkRequestPortOptions();
  const chosen = opts
    ? await ws.nav.serial.requestPort(opts)
    : await ws.nav.serial.requestPort();
  state.xteinkForcePortPicker = false;
  state.xteinkExplicitPortChosen = chosen;
  refreshAuthorizedWebSerialPorts().finally(() => {
    renderXteinkPortHelper();
  });
  return chosen;
}

async function promptDifferentXteinkPort() {
  state.xteinkForcePortPicker = true;
  state.xteinkExplicitPortChosen = null;
  renderXteinkPortHelper();
  const ws = getWebSerialState();
  if (!ws.hasSerial || !ws.nav?.serial) return;
  try {
    const opts = getXteinkRequestPortOptions();
    const chosen = opts
      ? await ws.nav.serial.requestPort(opts)
      : await ws.nav.serial.requestPort();
    state.xteinkForcePortPicker = false;
    state.xteinkExplicitPortChosen = chosen;
    await refreshAuthorizedWebSerialPorts();
  } catch (_) {
    // Keep xteinkForcePortPicker = true so next Flash/Switch opens browser picker
  }
  renderXteinkPortHelper();
}

function ingestXteinkUsbPorts(data) {
  const ports = Array.isArray(data?.ports) ? data.ports : [];
  const espPorts = ports.filter((p) => p && p.is_espressif && p.port);
  const curNames = espPorts.map((p) => String(p.port));

  if (curNames.length === 0) {
    state.xteinkExplicitPortChosen = null;
  }

  if (state.xteinkBaselineEspPorts === null) {
    state.xteinkBaselineEspPorts = curNames.slice();
  } else {
    const prevCount = state.xteinkBaselineEspPorts.length;
    // Drop any port that was unplugged so unplugging & replugging lights it up immediately!
    state.xteinkBaselineEspPorts = state.xteinkBaselineEspPorts.filter(
      (name) => curNames.indexOf(name) !== -1
    );
    if (state.xteinkBaselineEspPorts.length < prevCount) {
      // A port was unplugged — clear any cached SerialPort object so replug doesn't reuse a stale handle
      state.xteinkExplicitPortChosen = null;
    }
    const newlyAdded = curNames.filter(
      (name) => state.xteinkBaselineEspPorts.indexOf(name) === -1
    );
    if (newlyAdded.length > 0) {
      state.xteinkSessionArrivedPort = newlyAdded[0];
      for (const n of newlyAdded) {
        if (state.xteinkBaselineEspPorts.indexOf(n) === -1) {
          state.xteinkBaselineEspPorts.push(n);
        }
      }
    } else if (
      state.xteinkSessionArrivedPort &&
      curNames.indexOf(state.xteinkSessionArrivedPort) === -1
    ) {
      state.xteinkSessionArrivedPort = null;
    }
  }

  state.xteinkUsbPortsInfo = data || null;
  renderXteinkPortHelper();
}

function renderXteinkPortHelper() {
  const helperEl = queryRole("xteink-port-helper");
  const statusEl = queryRole("xteink-port-status");
  const btnChange = queryRole("xteink-btn-change-port");
  if (!statusEl) return;

  helperEl?.classList?.remove?.("is-detected", "is-new", "is-ambiguous");

  const data = state.xteinkUsbPortsInfo;
  const ports = Array.isArray(data?.ports) ? data.ports : [];
  const espPorts = ports.filter((p) => p && p.is_espressif && p.port);
  const curNames = espPorts.map((p) => String(p.port));
  const reusable = getReusableAuthorizedPort();
  const ws = getWebSerialState();

  if (btnChange) {
    const hasSavedPort =
      Boolean(reusable) ||
      Boolean(state.xteinkExplicitPortChosen) ||
      (Array.isArray(state.xteinkAuthorizedPorts) && state.xteinkAuthorizedPorts.length > 0);
    btnChange.hidden = !ws.hasSerial || !hasSavedPort || state.xteinkUsbBusy;
  }

  if (espPorts.length === 0) {
    statusEl.textContent =
      "🔌 No ESP32 USB device detected on this PC yet — plug in your Xteink via USB-C (data cable) and its COM port will light up here.";
    statusEl.innerHTML = escapeHtml(statusEl.textContent);
    return;
  }

  if (espPorts.length === 1) {
    const pName = curNames[0];
    const isFresh =
      state.xteinkSessionArrivedPort === pName ||
      (typeof espPorts[0].plugged_in_ago_sec === "number" && espPorts[0].plugged_in_ago_sec <= 60);
    helperEl?.classList?.add?.(isFresh ? "is-new" : "is-detected");
    const readySuffix = reusable ? " (previously authorized port ready)" : "";
    const plain = `🟢 Detected ESP32 on ${pName} — select ${pName} in the browser popup!${readySuffix}`;
    statusEl.textContent = plain;
    statusEl.innerHTML =
      `🟢 Detected ESP32 on <strong>${escapeHtml(pName)}</strong> — select <strong>${escapeHtml(pName)}</strong> in the browser popup!` +
      (reusable ? ` <span class="xteink-port-older">(authorized port ready)</span>` : "");
    return;
  }

  // 2+ Espressif ports (e.g. Waveshare Pendant on COM9 + Xteink on COM12)
  let highlighted = null;
  if (state.xteinkSessionArrivedPort && curNames.indexOf(state.xteinkSessionArrivedPort) !== -1) {
    highlighted = state.xteinkSessionArrivedPort;
  } else if (
    data?.recommendation_reason === "newly_plugged_in" &&
    data?.recommended_port &&
    curNames.indexOf(String(data.recommended_port)) !== -1
  ) {
    highlighted = String(data.recommended_port);
  } else {
    const recent = espPorts.filter(
      (p) => typeof p.plugged_in_ago_sec === "number" && p.plugged_in_ago_sec <= 60
    );
    if (recent.length === 1) {
      highlighted = String(recent[0].port);
    }
  }

  if (highlighted) {
    const olderList = curNames.filter((n) => n !== highlighted).join(", ");
    helperEl?.classList?.add?.("is-new");
    const plain = `🟢 Newly plugged in: ${highlighted} — select ${highlighted} in the browser popup! (other ESP32 port: ${olderList})`;
    statusEl.textContent = plain;
    statusEl.innerHTML =
      `<strong>🟢 Newly plugged in: ${escapeHtml(highlighted)} — select ${escapeHtml(highlighted)} in the browser popup!</strong> ` +
      `<span class="xteink-port-older">(older ESP32 port: ${escapeHtml(olderList)})</span>`;
    return;
  }

  helperEl?.classList?.add?.("is-ambiguous");
  const joined = curNames.join(", ");
  const ambigMsg = `🔌 Multiple ESP32 USB ports connected (${joined}) — unplug & replug your Xteink now and its exact COM port will highlight here!`;
  statusEl.textContent = ambigMsg;
  statusEl.innerHTML = escapeHtml(ambigMsg);
}

async function pollXteinkUsbPortsOnce() {
  if (state.xteinkUsbPollInFlight) return;
  state.xteinkUsbPollInFlight = true;
  try {
    const data = await apiGetJson("/api/monitor/xteink/usb-ports");
    ingestXteinkUsbPorts(data);
  } catch (_) {
    // Keep existing UI state on transient poll error
  } finally {
    state.xteinkUsbPollInFlight = false;
  }
}

function stopXteinkUsbPortPolling() {
  if (state.xteinkUsbPollTimerId !== null) {
    clearTimeout(state.xteinkUsbPollTimerId);
    state.xteinkUsbPollTimerId = null;
  }
}

function scheduleNextXteinkUsbPortPoll() {
  stopXteinkUsbPortPolling();
  if (!state.einkModalOpen) return;
  state.xteinkUsbPollTimerId = setTimeout(() => {
    state.xteinkUsbPollTimerId = null;
    if (!state.einkModalOpen) return;
    if (!isUiVisible() || state.xteinkUsbBusy) {
      scheduleNextXteinkUsbPortPoll();
      return;
    }
    pollXteinkUsbPortsOnce().finally(() => {
      scheduleNextXteinkUsbPortPoll();
    });
  }, XTEINK_USB_POLL_MS);
}

function startXteinkUsbPortPolling() {
  stopXteinkUsbPortPolling();
  if (!state.einkModalOpen) return;
  pollXteinkUsbPortsOnce().finally(() => {
    scheduleNextXteinkUsbPortPoll();
  });
}

function syncXteinkInstallerUi() {
  const boardSel = queryRole("xteink-board-select");
  const chosenBoard = XTEINK_BOARD_META[boardSel?.value]
    ? boardSel.value
    : XTEINK_BOARD_META[state.xteinkSelectedBoard]
      ? state.xteinkSelectedBoard
      : "x4pro";
  state.xteinkSelectedBoard = chosenBoard;
  const meta = XTEINK_BOARD_META[chosenBoard];

  const sdLink = queryRole("xteink-sd-bundle-link");
  if (sdLink) {
    sdLink.href = `/api/monitor/xteink/sd-bundle.zip?board=${encodeURIComponent(chosenBoard)}`;
    sdLink.download = `z1-monitor-xteink-${chosenBoard}-sd-bundle.zip`;
  }

  const fwNameEl = queryRole("xteink-fw-filename");
  if (fwNameEl) fwNameEl.textContent = meta.filename;
  const fwNameStepEl = queryRole("xteink-fw-filename-step");
  if (fwNameStepEl) fwNameStepEl.textContent = meta.filename;
  const fwNameSwitchEl = queryRole("xteink-fw-filename-switch");
  if (fwNameSwitchEl) fwNameSwitchEl.textContent = meta.filename;

  const cpNameEl = queryRole("xteink-cp-fw-filename");
  if (cpNameEl) cpNameEl.textContent = meta.crosspointFilename;
  const cpNameStepEl = queryRole("xteink-cp-fw-filename-step");
  if (cpNameStepEl) cpNameStepEl.textContent = meta.crosspointFilename;
  const cpPioEnvEl = queryRole("xteink-cp-pio-env");
  if (cpPioEnvEl) cpPioEnvEl.textContent = meta.pioEnv;

  const patchLink = queryRole("xteink-patch-download-link");
  if (patchLink && state.xteinkFirmwareInfo?.patch_url) {
    patchLink.href = state.xteinkFirmwareInfo.patch_url;
  }

  const hasFwInfo = Boolean(state.xteinkFirmwareInfo && Array.isArray(state.xteinkFirmwareInfo.boards));
  const srvBoard = (state.xteinkFirmwareInfo?.boards || []).find((b) => b.board === chosenBoard);
  const cpInfo = srvBoard?.crosspoint_dualboot || null;
  const cpAvailable = hasFwInfo ? Boolean(cpInfo && cpInfo.available) : true;

  const chkCrosspoint = queryRole("xteink-chk-flash-crosspoint");
  const optWrap = queryRole("xteink-dualboot-opt-wrap");
  const optHint = queryRole("xteink-dualboot-opt-hint");
  if (chkCrosspoint) {
    chkCrosspoint.disabled = state.xteinkUsbBusy || (hasFwInfo && !cpAvailable);
    if (hasFwInfo && !cpAvailable && chkCrosspoint.checked) {
      chkCrosspoint.checked = false;
    }
    optWrap?.classList?.toggle?.("is-disabled", Boolean(chkCrosspoint.disabled));
  }
  const alsoFlashCrosspoint = Boolean(chkCrosspoint?.checked) && cpAvailable;

  if (optHint) {
    if (hasFwInfo && !cpAvailable) {
      optHint.innerHTML =
        `<code>${escapeHtml(meta.crosspointFilename)}</code> is not built yet — use <code>crosspoint_dualboot_patch.diff</code> to build, or leave unchecked to preserve your existing CrossPoint 2.0.`;
    } else {
      const cpSize = cpInfo?.size_bytes ? ` (${escapeHtml(formatBytes(cpInfo.size_bytes))})` : "";
      optHint.innerHTML =
        `Installs CrossPoint 2.0 with a <strong>CNC Monitor</strong> tile in the top <strong>Header Quick-Settings Dropdown</strong> (Brightness / Warmth / Night / Orientation)${cpSize}; books &amp; settings in <code>spiffs</code> and MicroSD stay untouched.`;
    }
  }

  const boardMetaEl = queryRole("xteink-board-meta");
  if (boardMetaEl) {
    const sizeStr = srvBoard?.size_bytes ? ` · ${formatBytes(srvBoard.size_bytes)}` : "";
    const lanHost = state.xteinkFirmwareInfo?.lan_host;
    const lanPort = state.xteinkFirmwareInfo?.lan_port;
    const hostNote = lanHost ? ` · SD JSON pre-fills <code>${escapeHtml(lanHost)}:${escapeHtml(lanPort || 8421)}</code>` : "";
    const slotDesc = alsoFlashCrosspoint
      ? `reads your device's <code>0x8000</code> partition table and flashes CrossPoint 2.0 Dual-Boot to <code>ota_0</code> + Z1 Monitor to <code>ota_1</code>`
      : `reads <code>0x8000</code> + <code>otadata</code> and flashes Z1 Monitor into the inactive slot (preserving your active CrossPoint)`;
    boardMetaEl.innerHTML =
      `Requires <strong>${escapeHtml(meta.chipFamily)}</strong>${escapeHtml(sizeStr)} · ${slotDesc}${hostNote}`;
  }

  const ws = getWebSerialState();
  const btnFlash = queryRole("xteink-btn-flash-usb");
  const btnSwitch = queryRole("xteink-btn-switch-usb");
  const noticeEl = queryRole("xteink-usb-notice");

  if (btnFlash) {
    btnFlash.disabled = state.xteinkUsbBusy || !ws.hasSerial;
    btnFlash.textContent = alsoFlashCrosspoint
      ? "⚡ Flash Both Dual-Boot Slots via USB"
      : "⚡ Flash Z1 Monitor via USB (Preserve CrossPoint)";
  }
  if (btnSwitch) btnSwitch.disabled = state.xteinkUsbBusy || !ws.hasSerial;

  if (noticeEl) {
    if (ws.hasSerial) {
      noticeEl.hidden = true;
      noticeEl.innerHTML = "";
    } else if (!ws.isSecure) {
      noticeEl.hidden = false;
      noticeEl.innerHTML =
        `<strong>USB WebSerial needs <code>localhost</code> or <code>HTTPS</code>:</strong> ` +
        `Open <a href="${escapeHtml(ws.localhostUrl)}">${escapeHtml(ws.localhostUrl)}</a> (on this PC) or ` +
        `<a href="${escapeHtml(ws.httpsUrl)}">${escapeHtml(ws.httpsUrl)}</a> in Chrome/Edge to flash over USB — ` +
        `or click <strong>⬇ Download SD Update Bundle (.zip)</strong> above on any URL (no USB cable needed).`;
    } else {
      noticeEl.hidden = false;
      noticeEl.innerHTML =
        `<strong>USB WebSerial requires desktop Chrome or Edge:</strong> ` +
        `Open this page in Chrome/Edge to flash via USB, or use <strong>⬇ Download SD Update Bundle (.zip)</strong> above to install from MicroSD.`;
    }
  }

  renderXteinkPortHelper();
}

async function fetchXteinkFirmwareInfo() {
  if (state.standaloneMode) {
    let manifest = null;
    try {
      const mRes = await fetch("./firmware/manifest.json", { cache: "no-store" });
      if (mRes.ok) manifest = await mRes.json();
    } catch (_) {}
    state.standaloneManifest = manifest;
    const files = new Set(Array.isArray(manifest?.firmware_files) ? manifest.firmware_files : []);
    const boards = Object.entries(XTEINK_BOARD_META).map(([key, meta]) => {
      const hasFw = files.has(meta.filename);
      const hasCp = files.has(meta.crosspointFilename);
      return {
        board: key,
        available: hasFw,
        firmware_url: hasFw ? `./firmware/${meta.filename}` : null,
        crosspoint_dualboot: {
          available: hasCp,
          url: hasCp ? `./firmware/${meta.crosspointFilename}` : null,
        },
      };
    });
    const data = {
      ok: true,
      standalone: true,
      esptool_bundle_url: "./vendor/esptool-js.js",
      releases_url: manifest?.releases_url || "",
      boards,
    };
    state.xteinkFirmwareInfo = data;
    syncXteinkInstallerUi();
    return data;
  }
  const res = await fetch(resolveApiUrl("/api/monitor/xteink/firmware-info"), {
    cache: "no-store",
    headers: buildAuthHeaders({ "X-Z1-UI": isUiVisible() ? "1" : "0" }),
  });
  if (!res.ok) {
    throw new Error(`Could not fetch Xteink firmware info (HTTP ${res.status})`);
  }
  const data = await res.json();
  state.xteinkFirmwareInfo = data;
  syncXteinkInstallerUi();
  return data;
}

async function loadEsptoolModule() {
  if (typeof state.esptoolLoaderOverride === "function") {
    return state.esptoolLoaderOverride();
  }
  if (!_cachedEsptoolPromise) {
    const bundleUrl = state.xteinkFirmwareInfo?.esptool_bundle_url || "./vendor/esptool-js.js";
    _cachedEsptoolPromise = import(bundleUrl).catch((err) => {
      _cachedEsptoolPromise = null;
      throw err;
    });
  }
  return _cachedEsptoolPromise;
}

function setXteinkProgress(pct, label) {
  const wrap = queryRole("xteink-progress-wrap");
  const lblEl = queryRole("xteink-progress-label");
  const pctEl = queryRole("xteink-progress-pct");
  const fillEl = queryRole("xteink-progress-fill");
  if (wrap) wrap.hidden = false;
  const clamped = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
  if (lblEl && label !== undefined) lblEl.textContent = String(label);
  if (pctEl) pctEl.textContent = `${clamped}%`;
  if (fillEl && fillEl.style) fillEl.style.width = `${clamped}%`;
}

function appendXteinkLog(line, tone = "") {
  const logEl = queryRole("xteink-flash-log");
  if (!logEl) return;
  logEl.hidden = false;
  logEl.classList?.remove?.("is-error", "is-success");
  if (tone === "error") logEl.classList?.add?.("is-error");
  if (tone === "success") logEl.classList?.add?.("is-success");
  const clean = String(line ?? "").replace(/\r/g, "");
  if (!clean) return;
  logEl.textContent = logEl.textContent ? `${logEl.textContent}\n${clean}` : clean;
  if ("scrollTop" in logEl && "scrollHeight" in logEl) {
    logEl.scrollTop = logEl.scrollHeight;
  }
}

function resetXteinkLog() {
  const logEl = queryRole("xteink-flash-log");
  if (!logEl) return;
  logEl.hidden = false;
  logEl.classList?.remove?.("is-error", "is-success");
  logEl.textContent = "";
}

async function flashXteinkSecondarySlotViaUsb() {
  if (state.xteinkUsbBusy) return;
  const ws = getWebSerialState();
  if (!ws.hasSerial || !ws.nav?.serial) {
    syncXteinkInstallerUi();
    return;
  }

  const boardKey = state.xteinkSelectedBoard || "x4pro";
  const boardMeta = XTEINK_BOARD_META[boardKey] || XTEINK_BOARD_META.x4pro;
  const alsoFlashCrosspoint = Boolean(queryRole("xteink-chk-flash-crosspoint")?.checked);

  let port = null;
  try {
    // Select port synchronously within user gesture (or reuse unambiguous authorized port)
    port = await selectXteinkWebSerialPort(ws);
  } catch (err) {
    if (err?.name === "NotFoundError") return;
    resetXteinkLog();
    appendXteinkLog(`Serial port selection cancelled: ${err?.message || err}`, "error");
    return;
  }

  state.xteinkUsbBusy = true;
  syncXteinkInstallerUi();
  resetXteinkLog();
  setXteinkProgress(
    2,
    alsoFlashCrosspoint
      ? `Verifying manifest & loading ${boardMeta.crosspointFilename} + ${boardMeta.filename}…`
      : `Verifying manifest & loading ${boardMeta.filename}…`
  );

  let transport = null;
  try {
    const localFwFile = queryRole("xteink-local-fw-input")?.files?.[0] || null;
    const localCpFile = queryRole("xteink-local-cp-input")?.files?.[0] || null;

    const freshInfo = await fetchXteinkFirmwareInfo();
    const srvBoard = (freshInfo?.boards || []).find((b) => b.board === boardKey);
    if (!localFwFile && (!srvBoard || srvBoard.available === false)) {
      throw new Error(
        `Firmware binary (${boardMeta.filename}) is not hosted on this origin — download it from GitHub Releases and select it in the local .bin picker above.`
      );
    }

    const cpMeta = srvBoard?.crosspoint_dualboot || null;
    if (alsoFlashCrosspoint && !localCpFile) {
      if (!cpMeta || cpMeta.available !== true) {
        throw new Error(
          `Dual-Boot CrossPoint 2.0 image (${boardMeta.crosspointFilename}) is not available — refusing to skip ota_0. Select its .bin file above or uncheck the Dual-Boot CrossPoint option.`
        );
      }
    }

    const fwUrl = srvBoard?.firmware_url || resolveApiUrl(`/api/monitor/xteink/firmware/${encodeURIComponent(boardKey)}.bin`);
    const cpUrl =
      cpMeta?.url || resolveApiUrl(`/api/monitor/xteink/crosspoint-dualboot/${encodeURIComponent(boardKey)}.bin`);

    const [{ ESPLoader, Transport }, fwBuf, cpBuf] = await Promise.all([
      loadEsptoolModule(),
      localFwFile
        ? localFwFile.arrayBuffer()
        : fetch(fwUrl, { cache: "no-store", headers: buildAuthHeaders() }).then((r) => {
            if (!r.ok) throw new Error(`Could not download ${boardMeta.filename} (HTTP ${r.status})`);
            return r.arrayBuffer();
          }),
      alsoFlashCrosspoint
        ? localCpFile
          ? localCpFile.arrayBuffer()
          : fetch(cpUrl, { cache: "no-store", headers: buildAuthHeaders() }).then((r) => {
              if (!r.ok) throw new Error(`Could not download ${boardMeta.crosspointFilename} (HTTP ${r.status})`);
              return r.arrayBuffer();
            })
        : Promise.resolve(null),
    ]);

    const fwBytes = new Uint8Array(fwBuf);
    if (fwBytes.length < 256 || fwBytes[0] !== XTEINK_ESP_IMAGE_MAGIC) {
      throw new Error(`Invalid ESP firmware header in ${boardMeta.filename}`);
    }
    if (fwBytes.length > XTEINK_MAX_APP_IMAGE_BYTES) {
      throw new Error(`${boardMeta.filename} (${formatBytes(fwBytes.length)}) exceeds 16 MB flash capacity`);
    }
    const fwChipId = readEspImageHeaderChipId(fwBytes);
    if (fwChipId !== boardMeta.chipId) {
      throw new Error(
        `Chip header mismatch in ${boardMeta.filename} (got chip_id=${fwChipId}, expected ${boardMeta.chipId})`
      );
    }
    if (!bytesContainAscii(fwBytes, boardMeta.boardTag)) {
      throw new Error(`Missing CrossPoint board marker (${boardMeta.boardTag}) in ${boardMeta.filename}`);
    }
    if (!localFwFile && Number.isFinite(Number(srvBoard?.size_bytes)) && Number(srvBoard?.size_bytes) > 0) {
      if (fwBytes.length !== Number(srvBoard.size_bytes)) {
        throw new Error(
          `Size mismatch for ${boardMeta.filename} (downloaded ${fwBytes.length} B, expected ${srvBoard.size_bytes} B)`
        );
      }
    }
    if (!localFwFile && srvBoard?.sha256) {
      const actualFwSha = computeSha256Hex(fwBytes);
      if (actualFwSha !== String(srvBoard.sha256).toLowerCase()) {
        throw new Error(
          `SHA-256 verification failed for ${boardMeta.filename} (got ${actualFwSha.slice(0, 12)}…, expected ${String(srvBoard.sha256).slice(0, 12)}…)`
        );
      }
    }

    let cpBytes = null;
    if (alsoFlashCrosspoint) {
      if (!cpBuf) {
        throw new Error(`Could not load ${boardMeta.crosspointFilename}`);
      }
      cpBytes = new Uint8Array(cpBuf);
      if (cpBytes.length < 256 || cpBytes[0] !== XTEINK_ESP_IMAGE_MAGIC) {
        throw new Error(`Invalid ESP firmware header in ${boardMeta.crosspointFilename}`);
      }
      if (cpBytes.length > XTEINK_MAX_APP_IMAGE_BYTES) {
        throw new Error(
          `${boardMeta.crosspointFilename} (${formatBytes(cpBytes.length)}) exceeds 16 MB flash capacity`
        );
      }
      const cpChipId = readEspImageHeaderChipId(cpBytes);
      if (cpChipId !== boardMeta.chipId) {
        throw new Error(
          `Chip header mismatch in ${boardMeta.crosspointFilename} (got chip_id=${cpChipId}, expected ${boardMeta.chipId})`
        );
      }
      if (!bytesContainAscii(cpBytes, boardMeta.boardTag)) {
        throw new Error(
          `Missing CrossPoint board marker (${boardMeta.boardTag}) in ${boardMeta.crosspointFilename}`
        );
      }
      if (!localCpFile && Number.isFinite(Number(cpMeta?.size_bytes)) && Number(cpMeta?.size_bytes) > 0) {
        if (cpBytes.length !== Number(cpMeta.size_bytes)) {
          throw new Error(
            `Size mismatch for ${boardMeta.crosspointFilename} (downloaded ${cpBytes.length} B, expected ${cpMeta.size_bytes} B)`
          );
        }
      }
      if (cpMeta.sha256) {
        const actualCpSha = computeSha256Hex(cpBytes);
        if (actualCpSha !== String(cpMeta.sha256).toLowerCase()) {
          throw new Error(
            `SHA-256 verification failed for ${boardMeta.crosspointFilename} (got ${actualCpSha.slice(0, 12)}…, expected ${String(cpMeta.sha256).slice(0, 12)}…)`
          );
        }
      }
    }

    appendXteinkLog(
      alsoFlashCrosspoint
        ? `Verified ${boardMeta.crosspointFilename} (${formatBytes(cpBytes.length)}) + ${boardMeta.filename} (${formatBytes(fwBytes.length)}) SHA-256 OK. Connecting over USB…`
        : `Verified ${boardMeta.filename} (${formatBytes(fwBytes.length)}) SHA-256 OK. Connecting over USB…`
    );
    setXteinkProgress(8, "Connecting to Xteink bootloader…");

    const terminal = {
      clean() {},
      writeLine(data) {
        const msg = String(data || "").trim();
        if (msg && !msg.startsWith("Writing at 0x")) {
          appendXteinkLog(msg);
        }
      },
      write() {},
    };

    transport = new Transport(port, false);
    const esploader = new ESPLoader({
      transport,
      baudrate: 115200,
      romBaudrate: 115200,
      terminal,
    });

    const chipDesc = await esploader.main();
    const detectedFamily = normalizeDetectedChipFamily(esploader.chip?.CHIP_NAME || chipDesc);
    if (detectedFamily !== boardMeta.chipFamily) {
      throw new Error(
        `Chip mismatch: connected Xteink is ${detectedFamily}, but "${boardMeta.name}" requires ${boardMeta.chipFamily}. ` +
          `Select the matching Xteink model in the dropdown and try again.`
      );
    }

    if (!esploader.secureDownloadMode && typeof esploader.detectFlashSize === "function") {
      const detectedSize = await esploader.detectFlashSize();
      if (detectedSize) {
        const sizeMb = parseInt(String(detectedSize).replace(/MB$/i, ""), 10);
        if (Number.isFinite(sizeMb) && sizeMb < 16) {
          throw new Error(
            `Flash size check failed: dual-boot layout requires 16MB flash (detected ${detectedSize}).`
          );
        }
      }
    }

    const canReadSlots = Boolean(
      !esploader.secureDownloadMode && esploader.IS_STUB && typeof esploader.readFlash === "function"
    );
    if (!canReadSlots) {
      throw new Error(
        "Cannot read device partition table @ 0x8000 (flasher stub readFlash unavailable / Secure Download Mode active). Use the MicroSD Update Bundle instead."
      );
    }

    setXteinkProgress(12, "Reading device partition table @ 0x8000…");
    const ptableRaw = await readFlashSliceClean(
      esploader,
      transport,
      XTEINK_PARTITION_TABLE_OFFSET,
      XTEINK_PARTITION_TABLE_SIZE
    );
    const layout = resolveDeviceDualBootLayout(ptableRaw);
    appendXteinkLog(formatDevicePartitionLayoutLog(layout));

    setXteinkProgress(14, "Inspecting otadata & both OTA slots…");
    const existingOtadata = await readFlashSliceClean(
      esploader,
      transport,
      layout.otadata.offset,
      XTEINK_OTADATA_SIZE
    );
    const ota0Slice = await readFlashSliceClean(
      esploader,
      transport,
      layout.ota0.offset,
      XTEINK_SLOT_PROBE_BYTES
    );
    const ota1Slice = await readFlashSliceClean(
      esploader,
      transport,
      layout.ota1.offset,
      XTEINK_SLOT_PROBE_BYTES
    );

    const curOtadataInfo = getActiveOtadataSlotInfo(existingOtadata);
    const ota0Info = inspectXteinkSlotSlice(ota0Slice);
    const ota1Info = inspectXteinkSlotSlice(ota1Slice);

    appendXteinkLog(
      `Detected slots: active=${curOtadataInfo.activeSlot} (seq=${curOtadataInfo.curSeq}) · ` +
        `ota_0 (${formatHexAddr(layout.ota0.offset)})=${ota0Info.label} · ` +
        `ota_1 (${formatHexAddr(layout.ota1.offset)})=${ota1Info.label}`
    );

    let z1TargetSlot = "ota_1";
    let z1TargetAddr = layout.ota1.offset;
    let z1TargetPart = layout.ota1;

    if (alsoFlashCrosspoint) {
      z1TargetSlot = "ota_1";
      z1TargetAddr = layout.ota1.offset;
      z1TargetPart = layout.ota1;
      appendXteinkLog(
        `Dual-Boot install plan: CrossPoint 2.0 Dual-Boot -> ota_0 (${formatHexAddr(layout.ota0.offset)}) + ` +
          `Z1 CNC Monitor -> ota_1 (${formatHexAddr(layout.ota1.offset)}); spiffs & NVS untouched.`
      );
    } else {
      const choice = chooseSingleSlotZ1Target(curOtadataInfo, ota0Info, ota1Info, layout);
      z1TargetSlot = choice.targetSlot;
      z1TargetAddr = choice.targetAddr;
      z1TargetPart = z1TargetSlot === "ota_1" ? layout.ota1 : layout.ota0;
      if (choice.reason === "updating_existing_z1_slot") {
        appendXteinkLog(
          `Updating existing Z1 CNC Monitor in ${choice.targetSlot} (${formatHexAddr(choice.targetAddr)}); ` +
            `preserving ${choice.preservedInfo.label} in ${choice.preservedSlot} (${formatHexAddr(choice.preservedAddr)}).`
        );
      } else {
        appendXteinkLog(
          `Preserving active ${choice.preservedInfo.label} in ${choice.preservedSlot} (${formatHexAddr(choice.preservedAddr)}); ` +
            `installing Z1 CNC Monitor into inactive slot ${choice.targetSlot} (${formatHexAddr(choice.targetAddr)}).`
        );
      }
    }

    const spiffsPart = (layout.protectedPartitions || []).find(
      (p) => p.type === 0x01 && (p.subtype === 0x82 || /spiffs/i.test(p.label))
    );
    const spiffsNote = spiffsPart
      ? `, spiffs @ ${formatHexAddr(spiffsPart.offset)}`
      : "";
    if (alsoFlashCrosspoint && cpBytes.length > layout.ota0.size) {
      throw new Error(
        `${boardMeta.crosspointFilename} (${formatBytes(cpBytes.length)}) does not fit in device ota_0 partition @ ${formatHexAddr(layout.ota0.offset)} (size ${formatBytes(layout.ota0.size)}${spiffsNote}) — aborting without modifying flash.`
      );
    }
    if (fwBytes.length > z1TargetPart.size) {
      throw new Error(
        `${boardMeta.filename} (${formatBytes(fwBytes.length)}) does not fit in device ${z1TargetSlot} partition @ ${formatHexAddr(z1TargetPart.offset)} (size ${formatBytes(z1TargetPart.size)}${spiffsNote}) — aborting without modifying flash.`
      );
    }

    let baseOtadata = existingOtadata;
    const otherSlot = z1TargetSlot === "ota_1" ? "ota_0" : "ota_1";
    const otherInfo = otherSlot === "ota_0" ? ota0Info : ota1Info;
    if (alsoFlashCrosspoint || otherInfo.hasValidMagic) {
      const curState = getActiveOtadataSlotInfo(baseOtadata);
      if (!curState.curSeq || curState.activeSlot === z1TargetSlot) {
        // Ensure the untouched/opposite sector retains a valid entry for rollback/switching!
        baseOtadata = buildNextOtadataBytes(otherSlot, baseOtadata);
      }
    }
    const otadataBytes = buildNextOtadataBytes(z1TargetSlot, baseOtadata);
    const activeInfo = getActiveOtadataSlotInfo(otadataBytes);

    const safetyOpts = alsoFlashCrosspoint
      ? {
          partitionLayout: layout,
          allowPrimaryCrosspoint: true,
          expectedChipId: boardMeta.chipId,
          expectedBoardTag: boardMeta.boardTag,
        }
      : {
          partitionLayout: layout,
          allowPrimarySingleSlot: z1TargetAddr === layout.ota0.offset,
          allowedAppAddress: z1TargetAddr,
          expectedChipId: boardMeta.chipId,
          expectedBoardTag: boardMeta.boardTag,
        };

    const fullPlannedFiles = alsoFlashCrosspoint
      ? [
          { data: cpBytes, address: layout.ota0.offset },
          { data: fwBytes, address: layout.ota1.offset },
          { data: otadataBytes, address: layout.otadata.offset },
        ]
      : [
          { data: fwBytes, address: z1TargetAddr },
          { data: otadataBytes, address: layout.otadata.offset },
        ];
    assertSafeDualBootFlashPlan({ eraseAll: false, fileArray: fullPlannedFiles }, safetyOpts);

    const writePartitionAndVerify = async ({
      stepLabel,
      progressStart,
      progressSpan,
      address,
      data,
      slotLabel,
      verifyOpts,
    }) => {
      appendXteinkLog(`${stepLabel}...`);
      setXteinkProgress(progressStart, `${stepLabel}…`);
      const stepPlan = {
        fileArray: [{ data, address }],
        flashSize: "keep",
        flashMode: "keep",
        flashFreq: "keep",
        eraseAll: false,
        compress: true,
        reportProgress(_fileIdx, written, total) {
          const ratio = total > 0 ? written / total : 0;
          setXteinkProgress(progressStart + ratio * progressSpan, `${stepLabel}…`);
        },
      };
      assertSafeDualBootFlashPlan(stepPlan, safetyOpts);
      await esploader.writeFlash(stepPlan);
      await verifyFlashWriteReadback(esploader, transport, address, data, slotLabel, verifyOpts);
    };

    if (alsoFlashCrosspoint) {
      await writePartitionAndVerify({
        stepLabel: `[1/3] Flashing CrossPoint 2.0 Dual-Boot -> ota_0 (${formatHexAddr(layout.ota0.offset)})`,
        progressStart: 16,
        progressSpan: 48,
        address: layout.ota0.offset,
        data: cpBytes,
        slotLabel: "ota_0",
        verifyOpts: {},
      });
      await writePartitionAndVerify({
        stepLabel: `[2/3] Flashing Z1 CNC Monitor -> ota_1 (${formatHexAddr(layout.ota1.offset)})`,
        progressStart: 65,
        progressSpan: 27,
        address: layout.ota1.offset,
        data: fwBytes,
        slotLabel: "ota_1",
        verifyOpts: { expectZ1Monitor: true },
      });
      await writePartitionAndVerify({
        stepLabel: `[3/3] Updating otadata (${formatHexAddr(layout.otadata.offset)} -> ota_1)`,
        progressStart: 94,
        progressSpan: 4,
        address: layout.otadata.offset,
        data: otadataBytes,
        slotLabel: "otadata",
        verifyOpts: { expectedActiveSlot: "ota_1" },
      });
      appendXteinkLog(
        `Verified on-chip readback: CrossPoint 2.0 @ ota_0 (${formatHexAddr(layout.ota0.offset)}), ` +
          `Z1 CNC Monitor @ ota_1 (${formatHexAddr(layout.ota1.offset)}), ` +
          `otadata (${formatHexAddr(layout.otadata.offset)}) -> ota_1.`
      );
    } else {
      await writePartitionAndVerify({
        stepLabel: `[1/2] Flashing Z1 CNC Monitor -> ${z1TargetSlot} (${formatHexAddr(z1TargetAddr)})`,
        progressStart: 16,
        progressSpan: 76,
        address: z1TargetAddr,
        data: fwBytes,
        slotLabel: z1TargetSlot,
        verifyOpts: { expectZ1Monitor: true },
      });
      await writePartitionAndVerify({
        stepLabel: `[2/2] Updating otadata (${formatHexAddr(layout.otadata.offset)} -> ${z1TargetSlot})`,
        progressStart: 94,
        progressSpan: 4,
        address: layout.otadata.offset,
        data: otadataBytes,
        slotLabel: "otadata",
        verifyOpts: { expectedActiveSlot: z1TargetSlot },
      });
      appendXteinkLog(
        `Verified on-chip readback: Z1 CNC Monitor @ ${z1TargetSlot} (${formatHexAddr(z1TargetAddr)}), ` +
          `otadata (${formatHexAddr(layout.otadata.offset)}) -> ${z1TargetSlot}.`
      );
    }

    setXteinkProgress(100, "Rebooting into Z1 Monitor…");
    await esploader.after("hard_reset");
    appendXteinkLog(
      alsoFlashCrosspoint
        ? `Done! Flashed ${boardMeta.crosspointFilename} (ota_0 @ ${formatHexAddr(layout.ota0.offset)}) + ${boardMeta.filename} (ota_1 @ ${formatHexAddr(layout.ota1.offset)}) and set otadata seq=${activeInfo.curSeq} -> ota_1. ~2s 2-way switching via the CrossPoint Header Dropdown is ready!`
        : `Done! Flashed ${boardMeta.filename} to ${z1TargetSlot} (${formatHexAddr(z1TargetAddr)}) and set otadata seq=${activeInfo.curSeq} -> ${z1TargetSlot}. Rebooting into Z1 Monitor!`,
      "success"
    );
  } catch (err) {
    setXteinkProgress(0, "USB flash aborted");
    appendXteinkLog(`Error: ${err?.message || err}`, "error");
  } finally {
    if (transport && typeof transport.disconnect === "function") {
      try {
        await transport.disconnect();
      } catch (_) {}
    }
    state.xteinkUsbBusy = false;
    syncXteinkInstallerUi();
  }
}

const flashXteinkViaUsb = flashXteinkSecondarySlotViaUsb;

async function switchXteinkBootSlotViaUsb() {
  if (state.xteinkUsbBusy) return;
  const ws = getWebSerialState();
  if (!ws.hasSerial || !ws.nav?.serial) {
    syncXteinkInstallerUi();
    return;
  }

  let port = null;
  try {
    port = await selectXteinkWebSerialPort(ws);
  } catch (err) {
    if (err?.name === "NotFoundError") return;
    resetXteinkLog();
    appendXteinkLog(`Serial port selection cancelled: ${err?.message || err}`, "error");
    return;
  }

  state.xteinkUsbBusy = true;
  syncXteinkInstallerUi();
  resetXteinkLog();
  setXteinkProgress(10, "Connecting over USB to switch boot slot…");

  let transport = null;
  try {
    const { ESPLoader, Transport } = await loadEsptoolModule();
    const terminal = {
      clean() {},
      writeLine(data) {
        const msg = String(data || "").trim();
        if (msg && !msg.startsWith("Writing at 0x")) appendXteinkLog(msg);
      },
      write() {},
    };

    transport = new Transport(port, false);
    const esploader = new ESPLoader({
      transport,
      baudrate: 115200,
      romBaudrate: 115200,
      terminal,
    });

    await esploader.main();
    if (esploader.secureDownloadMode || !esploader.IS_STUB || typeof esploader.readFlash !== "function") {
      throw new Error("Reading current boot slot requires flasher stub support (Secure Download Mode is active).");
    }

    setXteinkProgress(25, "Reading device partition table @ 0x8000…");
    const ptableRaw = await readFlashSliceClean(
      esploader,
      transport,
      XTEINK_PARTITION_TABLE_OFFSET,
      XTEINK_PARTITION_TABLE_SIZE
    );
    const layout = resolveDeviceDualBootLayout(ptableRaw);
    appendXteinkLog(formatDevicePartitionLayoutLog(layout));

    setXteinkProgress(40, `Reading otadata (${formatHexAddr(layout.otadata.offset)})…`);
    const existingOtadata = await readFlashSliceClean(
      esploader,
      transport,
      layout.otadata.offset,
      XTEINK_OTADATA_SIZE
    );
    const curInfo = getActiveOtadataSlotInfo(existingOtadata);
    const targetSlot = curInfo.activeSlot === "ota_1" ? "ota_0" : "ota_1";
    const targetAddr = targetSlot === "ota_1" ? layout.ota1.offset : layout.ota0.offset;

    setXteinkProgress(58, `Inspecting firmware in ${targetSlot} (${formatHexAddr(targetAddr)})…`);
    const targetSlice = await readFlashSliceClean(
      esploader,
      transport,
      targetAddr,
      XTEINK_SLOT_PROBE_BYTES
    );
    const targetApp = inspectXteinkSlotSlice(targetSlice);
    const fallbackName = `${targetSlot} @ ${formatHexAddr(targetAddr)}`;
    if (!targetApp.hasValidMagic) {
      throw new Error(
        `Cannot switch to ${fallbackName}: slot has no valid firmware (missing 0xE9 header). ` +
          `Click "⚡ Flash Z1 Monitor via USB" first.`
      );
    }
    const targetLabel = `${targetApp.label} (${targetSlot} @ ${formatHexAddr(targetAddr)})`;

    const nextOtadata = buildNextOtadataBytes(targetSlot, existingOtadata);
    const nextInfo = getActiveOtadataSlotInfo(nextOtadata);
    const switchPlan = {
      fileArray: [{ data: nextOtadata, address: layout.otadata.offset }],
      flashSize: "keep",
      flashMode: "keep",
      flashFreq: "keep",
      eraseAll: false,
      compress: true,
    };
    assertSafeDualBootFlashPlan(switchPlan, { partitionLayout: layout });

    setXteinkProgress(82, `Writing otadata -> ${targetSlot}…`);
    await esploader.writeFlash(switchPlan);
    await verifyFlashWriteReadback(
      esploader,
      transport,
      layout.otadata.offset,
      nextOtadata,
      "otadata",
      { expectedActiveSlot: targetSlot }
    );
    setXteinkProgress(100, `Rebooting into ${targetSlot}…`);
    await esploader.after("hard_reset");
    appendXteinkLog(
      `Switched active boot slot from ${curInfo.activeSlot} to ${targetLabel} (seq=${nextInfo.curSeq}). Rebooting now!`,
      "success"
    );
  } catch (err) {
    setXteinkProgress(0, "Slot switch aborted");
    appendXteinkLog(`Error: ${err?.message || err}`, "error");
  } finally {
    if (transport && typeof transport.disconnect === "function") {
      try {
        await transport.disconnect();
      } catch (_) {}
    }
    state.xteinkUsbBusy = false;
    syncXteinkInstallerUi();
  }
}

function selectElementText(el) {
  if (!el) return false;
  try {
    const sel =
      typeof window !== "undefined" && window && typeof window.getSelection === "function"
        ? window.getSelection()
        : typeof document !== "undefined" && typeof document.getSelection === "function"
          ? document.getSelection()
          : null;
    if (!sel || typeof document === "undefined" || typeof document.createRange !== "function") {
      return false;
    }
    const range = document.createRange();
    range.selectNodeContents(el);
    if (typeof sel.removeAllRanges === "function") sel.removeAllRanges();
    if (typeof sel.addRange === "function") sel.addRange(range);
    return true;
  } catch (_) {
    return false;
  }
}

function fallbackExecCommandCopy(text, containerEl = null) {
  if (typeof document === "undefined" || typeof document.createElement !== "function") {
    return false;
  }
  const str = String(text ?? "");
  if (!str) return false;

  const ta = document.createElement("textarea");
  ta.value = str;
  ta.readOnly = true;
  ta.setAttribute?.("readonly", "");
  ta.setAttribute?.("aria-hidden", "true");
  if (ta.style) {
    ta.style.cssText =
      "position: fixed; top: 0; left: 0; width: 2em; height: 2em; padding: 0; border: 0; outline: none; box-shadow: none; background: transparent; opacity: 0; pointer-events: none;";
    ta.style.position = "fixed";
    ta.style.top = "0";
    ta.style.left = "0";
    ta.style.width = "2em";
    ta.style.height = "2em";
    ta.style.padding = "0";
    ta.style.border = "0";
    ta.style.outline = "none";
    ta.style.boxShadow = "none";
    ta.style.background = "transparent";
    ta.style.opacity = "0";
    ta.style.pointerEvents = "none";
  }

  const host = containerEl || document.body || document.documentElement;
  const prevActive = document.activeElement || null;
  let ok = false;

  try {
    host?.appendChild?.(ta);
    ta.focus?.({ preventScroll: true });
    ta.select?.();
    ta.setSelectionRange?.(0, str.length);
    ok = Boolean(document.execCommand && document.execCommand("copy"));
  } catch (_) {
    ok = false;
  } finally {
    try {
      if (typeof ta.remove === "function") {
        ta.remove();
      } else if (ta.parentNode && typeof ta.parentNode.removeChild === "function") {
        ta.parentNode.removeChild(ta);
      } else if (host && typeof host.removeChild === "function") {
        host.removeChild(ta);
      }
    } catch (_) {}
    if (prevActive && prevActive !== ta) {
      try {
        prevActive.focus?.({ preventScroll: true });
      } catch (_) {}
    }
  }

  return ok;
}

async function copyTextToClipboard(text, containerEl = null) {
  const str = String(text ?? "");
  if (!str) return false;

  const nav =
    typeof navigator !== "undefined" && navigator
      ? navigator
      : typeof window !== "undefined" && window
        ? window.navigator
        : undefined;
  const isSecure =
    typeof window !== "undefined" && window && "isSecureContext" in window
      ? Boolean(window.isSecureContext)
      : typeof isSecureContext !== "undefined"
        ? Boolean(isSecureContext)
        : false;

  if (!isSecure || !nav || !nav.clipboard || typeof nav.clipboard.writeText !== "function") {
    return fallbackExecCommandCopy(str, containerEl);
  }

  try {
    await nav.clipboard.writeText(str);
    return true;
  } catch (_) {
    return fallbackExecCommandCopy(str, containerEl);
  }
}

async function handleDocumentCopyClick(e) {
  const rawTarget = e?.target;
  const targetElem =
    rawTarget && typeof rawTarget.closest === "function"
      ? rawTarget
      : rawTarget?.parentElement || null;
  const btn =
    targetElem?.closest?.("[data-copy-target]") ||
    (rawTarget?.dataset?.copyTarget ? rawTarget : null);

  if (btn) {
    const targetId = btn.dataset?.copyTarget || btn.getAttribute?.("data-copy-target");
    const targetEl = targetId ? $(targetId) : null;
    if (!targetEl) return false;

    let text = String(targetEl.textContent || "").trim();
    if (!text) return false;
    if (text.startsWith("/") && window.location?.origin) {
      text = `${window.location.origin}${text}`;
    }

    if (btn.dataset && !btn.dataset.origLabel) {
      btn.dataset.origLabel = btn.textContent;
    }
    const origLabel = btn.dataset?.origLabel || "Copy";
    clearTimeout(btn._copyFeedbackTimer);

    const containerEl = btn.closest?.(".modal-dialog") || document.body;
    const copied = await copyTextToClipboard(text, containerEl);

    clearTimeout(btn._copyFeedbackTimer);
    if (copied) {
      btn.textContent = "Copied ✓";
      btn.classList?.add?.("is-copied");
      btn._copyFeedbackTimer = setTimeout(() => {
        btn.textContent = btn.dataset?.origLabel || origLabel;
        btn.classList?.remove?.("is-copied");
        btn._copyFeedbackTimer = null;
      }, 1500);
    } else {
      btn.classList?.remove?.("is-copied");
      selectElementText(targetEl);
      btn.textContent = "Ctrl+C to copy";
      btn._copyFeedbackTimer = setTimeout(() => {
        btn.textContent = btn.dataset?.origLabel || origLabel;
        btn._copyFeedbackTimer = null;
      }, 1800);
    }
    return copied;
  }

  const codeEl = targetElem?.closest?.(".url-copy-row code");
  if (codeEl) {
    selectElementText(codeEl);
  }
  return false;
}

// ----------------------------------------------------------------------------
// Event Listeners & Initialization
// ----------------------------------------------------------------------------
function bindEvents() {
  if (els.pollRateSelect) {
    els.pollRateSelect.addEventListener("change", () => {
      const chosen = Number(els.pollRateSelect.value);
      state.pollIntervalMs = VALID_POLL_INTERVALS_MS.includes(chosen)
        ? chosen
        : DEFAULT_POLL_INTERVAL_MS;
      try {
        localStorage.setItem("z1_monitor_poll_ms", String(state.pollIntervalMs));
      } catch (_) {}
      scheduleNextPoll();
    });
  }

  els.btnThemeToggle.addEventListener("click", () => {
    applyTheme(state.theme === "eink" ? "dark" : "eink");
  });

  els.btnSoundToggle.addEventListener("click", () => {
    toggleSoundAlerts();
  });

  els.btnTestSound.addEventListener("click", () => {
    ensureAudioContext();
    playToolChangeChime();
  });

  els.btnMuteCurrentAlert.addEventListener("click", () => {
    if (state.lastAlertSignature) {
      state.mutedAlertSignature = state.lastAlertSignature;
    }
  });

  // Companion Modal
  els.btnOpenCompanion.addEventListener("click", openCompanionModal);
  els.btnOpenCompanionCard.addEventListener("click", openCompanionModal);
  els.btnCloseCompanion.addEventListener("click", closeCompanionModal);
  els.btnRefreshEink.addEventListener("click", refreshEinkPreview);
  els.btnEinkTogglePos.addEventListener("click", () => {
    state.einkShowPos = !state.einkShowPos;
    setEinkView(state.einkView);
  });
  els.btnEinkSleepFmt.addEventListener("click", () => {
    state.sleepFmt = state.sleepFmt === "12h" ? "24h" : "12h";
    setEinkView(state.einkView);
  });
  document.querySelectorAll("[data-eink-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      setEinkView(btn.dataset.einkView || "overview");
    });
  });
  els.companionModal.addEventListener("click", (e) => {
    if (e.target === els.companionModal) closeCompanionModal();
  });

  if (typeof document !== "undefined" && document && typeof document.addEventListener === "function") {
    document.addEventListener("click", handleDocumentCopyClick);
    document.addEventListener("visibilitychange", handleVisibilityChange);
  }

  // Discovered Z1 selection & Connect / Disconnect
  els.inputHost?.addEventListener?.("input", () => {
    state.userEditedHost = true;
  });
  els.inputPort?.addEventListener?.("input", () => {
    state.userEditedHost = true;
  });

  els.discoveredSelect.addEventListener("change", () => {
    const val = els.discoveredSelect.value;
    if (!val) return;
    state.userEditedHost = true;
    const [ip, port] = val.split(":");
    if (ip) els.inputHost.value = ip;
    if (port) els.inputPort.value = port;
  });

  els.btnConnect.addEventListener("click", async () => {
    const host = els.inputHost.value.trim();
    const port = Number(els.inputPort.value) || 2222;
    if (!host) {
      els.inputHost.focus();
      return;
    }
    state.hasHydratedSavedHost = true;
    try {
      localStorage.setItem("z1_monitor_last_host", host);
      localStorage.setItem("z1_monitor_last_port", String(port));
    } catch (_) {}
    try {
      const updated = await apiPostJson("/api/monitor/connect", {
        host,
        port,
        auto_reconnect: true,
      });
      ingestStatus(updated);
    } catch (err) {
      els.connErrorBanner.hidden = false;
      els.connErrorBanner.textContent = err.message;
    }
  });

  els.btnDisconnect.addEventListener("click", async () => {
    try {
      const updated = await apiPostJson("/api/monitor/disconnect", {});
      els.cncFilesPanel.hidden = true;
      ingestStatus(updated);
    } catch (_) {}
  });

  // CNC SD File Browser, 1-Click Load Active Job & Local .NC Save
  els.btnLoadActiveSdJob.addEventListener("click", () => {
    const sdName = state.lastStatus?.machine?.sd_filename;
    if (sdName) {
      downloadSdFileIntoMonitor(sdName, { select: true, saveLocally: false });
    }
  });

  els.btnBrowseCncFiles.addEventListener("click", () => {
    const opening = els.cncFilesPanel.hidden;
    els.cncFilesPanel.hidden = !opening;
    if (opening) {
      fetchAndRenderCncFiles();
    }
  });

  els.btnRefreshCncFiles.addEventListener("click", () => {
    fetchAndRenderCncFiles();
  });

  els.btnCloseCncFiles.addEventListener("click", () => {
    els.cncFilesPanel.hidden = true;
  });

  els.cncFilesList.addEventListener("click", (e) => {
    const loadBtn = e.target.closest("[data-sd-load]");
    if (loadBtn) {
      downloadSdFileIntoMonitor(loadBtn.dataset.sdLoad, { select: true, saveLocally: false });
      return;
    }
    const saveBtn = e.target.closest("[data-sd-save]");
    if (saveBtn) {
      const path = saveBtn.dataset.sdSave;
      const name = saveBtn.dataset.sdName || baseFilename(path);
      const alreadyLoaded = saveBtn.dataset.sdLoaded === "1";
      if (alreadyLoaded) {
        triggerBrowserNcDownload(name);
      } else {
        const selectIt = !state.lastStatus?.job?.loaded;
        downloadSdFileIntoMonitor(path, { select: selectIt, saveLocally: true });
      }
    }
  });

  els.btnDownloadLocalNc.addEventListener("click", () => {
    const job = state.lastStatus?.job;
    if (!job?.loaded || !job?.filename) return;
    const jobsList = state.lastStatus?.available_jobs || state.lastStatus?.registered_jobs || [];
    const matched = jobsList.find((j) => j.filename === job.filename);
    triggerBrowserNcDownload(job.filename, job.download_url || matched?.download_url || null);
  });

  // Demo controls
  const sendDemoAction = async (payload) => {
    try {
      const updated = await apiPostJson("/api/monitor/demo", payload);
      ingestStatus(updated);
    } catch (err) {
      alert(`Demo error: ${err.message}`);
    }
  };

  els.btnStartDemo.addEventListener("click", () => sendDemoAction({ action: "start" }));
  els.btnPauseDemo.addEventListener("click", () => sendDemoAction({ action: "toggle_pause" }));
  els.btnDemoJumpTool.addEventListener("click", () => sendDemoAction({ action: "jump_next_tool" }));
  els.btnDemoResumeTool.addEventListener("click", () => sendDemoAction({ action: "resume_tool" }));
  els.btnHeroResumeDemo.addEventListener("click", () => sendDemoAction({ action: "resume_tool" }));
  els.btnStopDemo.addEventListener("click", () => sendDemoAction({ action: "stop" }));

  let overrideTimer = null;
  els.demoOverrideSlider.addEventListener("input", () => {
    state.draggingOverrideUntilMs = performance.now() + 900;
    const pct = Number(els.demoOverrideSlider.value);
    els.demoOverrideVal.textContent = `${pct}%`;
    clearTimeout(overrideTimer);
    overrideTimer = setTimeout(() => {
      sendDemoAction({ action: "set_override", override_pct: pct });
    }, 60);
  });

  document.querySelectorAll("[data-override]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pct = Number(btn.dataset.override);
      els.demoOverrideSlider.value = String(pct);
      els.demoOverrideVal.textContent = `${pct}%`;
      sendDemoAction({ action: "set_override", override_pct: pct });
    });
  });

  document.querySelectorAll("[data-warp]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mult = Number(btn.dataset.warp);
      sendDemoAction({ action: "set_speed", speed_mult: mult });
    });
  });

  let seekTimer = null;
  els.demoSeekSlider.addEventListener("input", () => {
    state.draggingSeekUntilMs = performance.now() + 900;
    const pct = Number(els.demoSeekSlider.value);
    els.demoSeekVal.textContent = `${pct.toFixed(1)}%`;
    clearTimeout(seekTimer);
    seekTimer = setTimeout(() => {
      sendDemoAction({ action: "seek_pct", pct });
    }, 60);
  });

  // Click on proportional timeline bar to seek when in Demo mode
  els.timelineTrack.addEventListener("click", (e) => {
    if (state.lastStatus?.connection?.mode !== "demo") return;
    const rect = els.timelineTrack.getBoundingClientRect();
    if (rect.width <= 0) return;
    const clickRatio = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    const segs = state.lastStatus?.segments || [];
    const job = state.lastStatus?.job || {};
    if (segs.length > 0 && job.base_total_sec > 0) {
      const rawDurs = segs.map((s) => Math.max(0.5, Number(s.base_duration_sec || 1)));
      const totalRaw = rawDurs.reduce((a, b) => a + b, 0) || 1;
      const minFloorPct = Math.min(3.0, 40 / segs.length);
      const prelim = rawDurs.map((d) => Math.max(minFloorPct, (d / totalRaw) * 100));
      const prelimSum = prelim.reduce((a, b) => a + b, 0) || 100;
      const visualFracs = prelim.map((p) => p / prelimSum);

      let accVis = 0;
      let accBaseSec = 0;
      for (let i = 0; i < segs.length; i++) {
        const nextVis = accVis + visualFracs[i];
        const segDur = Number(segs[i].base_duration_sec || 0);
        if (clickRatio <= nextVis || i === segs.length - 1) {
          const localFrac = visualFracs[i] > 0 ? (clickRatio - accVis) / visualFracs[i] : 0;
          const targetSec = accBaseSec + Math.min(1, Math.max(0, localFrac)) * segDur;
          const targetPct = (targetSec / job.base_total_sec) * 100;
          sendDemoAction({ action: "seek_pct", pct: Math.min(100, Math.max(0, targetPct)) });
          return;
        }
        accVis = nextVis;
        accBaseSec += segDur;
      }
    }
    sendDemoAction({ action: "seek_pct", pct: clickRatio * 100 });
  });

  // .NC Loader & Job Selector
  els.btnBrowseNc.addEventListener("click", () => els.ncFileInput.click());
  els.ncFileInput.addEventListener("change", () => {
    const file = els.ncFileInput.files?.[0];
    if (file) handleLoadNcFile(file);
    els.ncFileInput.value = "";
  });

  els.ncDropZone.addEventListener("dragover", (e) => {
    e.preventDefault();
    els.ncDropZone.classList.add("is-dragover");
  });
  els.ncDropZone.addEventListener("dragleave", () => {
    els.ncDropZone.classList.remove("is-dragover");
  });
  els.ncDropZone.addEventListener("drop", (e) => {
    e.preventDefault();
    els.ncDropZone.classList.remove("is-dragover");
    const file = e.dataTransfer?.files?.[0];
    if (file) handleLoadNcFile(file);
  });

  els.jobSelect.addEventListener("change", async () => {
    const filename = els.jobSelect.value;
    if (!filename) return;
    try {
      const updated = await apiPostJson("/api/monitor/select-job", { filename });
      ingestStatus(updated);
    } catch (err) {
      alert(`Could not select job: ${err.message}`);
    }
  });
}

function init() {
  initTheme();
  try {
    const savedHost = localStorage.getItem("z1_monitor_last_host");
    const savedPort = localStorage.getItem("z1_monitor_last_port");
    const savedSound = localStorage.getItem("z1_monitor_sound");
    if (savedHost) els.inputHost.value = savedHost;
    if (savedPort) els.inputPort.value = savedPort;
    if (savedSound === "1") {
      state.soundEnabled = true;
      updateSoundButtonUi();
    }
    const qpPoll = Number(new URLSearchParams(window.location.search).get("poll_ms") || 0);
    const savedPoll = Number(localStorage.getItem("z1_monitor_poll_ms") || 0);
    const initPoll = VALID_POLL_INTERVALS_MS.includes(qpPoll)
      ? qpPoll
      : VALID_POLL_INTERVALS_MS.includes(savedPoll)
        ? savedPoll
        : DEFAULT_POLL_INTERVAL_MS;
    state.pollIntervalMs = initPoll;
    if (els.pollRateSelect) {
      els.pollRateSelect.value = String(initPoll);
    }
  } catch (_) {}

  bindEvents();
  const xteinkBoardSelect = queryRole("xteink-board-select");
  const xteinkBtnFlashUsb = queryRole("xteink-btn-flash-usb");
  const xteinkBtnSwitchUsb = queryRole("xteink-btn-switch-usb");
  const xteinkChkCrosspoint = queryRole("xteink-chk-flash-crosspoint");
  const xteinkChkShowAllPorts = queryRole("xteink-chk-show-all-ports");
  const xteinkBtnChangePort = queryRole("xteink-btn-change-port");
  if (xteinkBoardSelect) {
    try {
      const savedBoard = localStorage.getItem("z1_monitor_xteink_board");
      if (savedBoard && XTEINK_BOARD_META[savedBoard]) {
        xteinkBoardSelect.value = savedBoard;
        state.xteinkSelectedBoard = savedBoard;
      }
    } catch (_) {}
    xteinkBoardSelect.addEventListener("change", () => {
      const chosen = XTEINK_BOARD_META[xteinkBoardSelect.value] ? xteinkBoardSelect.value : "x4pro";
      state.xteinkSelectedBoard = chosen;
      try {
        localStorage.setItem("z1_monitor_xteink_board", chosen);
      } catch (_) {}
      syncXteinkInstallerUi();
    });
  }
  if (xteinkChkCrosspoint) {
    xteinkChkCrosspoint.addEventListener("change", () => {
      syncXteinkInstallerUi();
    });
  }
  if (xteinkChkShowAllPorts) {
    xteinkChkShowAllPorts.addEventListener("change", () => {
      renderXteinkPortHelper();
    });
  }
  if (xteinkBtnChangePort) {
    xteinkBtnChangePort.addEventListener("click", () => {
      promptDifferentXteinkPort();
    });
  }
  if (xteinkBtnFlashUsb) {
    xteinkBtnFlashUsb.addEventListener("click", () => {
      flashXteinkSecondarySlotViaUsb();
    });
  }
  if (xteinkBtnSwitchUsb) {
    xteinkBtnSwitchUsb.addEventListener("click", () => {
      switchXteinkBootSlotViaUsb();
    });
  }
  const initWs = getWebSerialState();
  if (initWs.hasSerial && typeof initWs.nav?.serial?.addEventListener === "function") {
    const onSerialConnect = () => {
      if (!state.einkModalOpen) return;
      refreshAuthorizedWebSerialPorts().finally(() => {
        pollXteinkUsbPortsOnce();
      });
    };
    const onSerialDisconnect = () => {
      state.xteinkExplicitPortChosen = null;
      if (!state.einkModalOpen) return;
      refreshAuthorizedWebSerialPorts().finally(() => {
        pollXteinkUsbPortsOnce();
      });
    };
    initWs.nav.serial.addEventListener("connect", onSerialConnect);
    initWs.nav.serial.addEventListener("disconnect", onSerialDisconnect);
  }
  syncXteinkInstallerUi();

  const remoteKeysDrawer = document.querySelector?.('[data-role="remote-keys-drawer"]');
  const btnRefreshKeys = document.querySelector?.('[data-role="btn-refresh-keys"]');
  if (remoteKeysDrawer) {
    remoteKeysDrawer.addEventListener("toggle", () => {
      if (remoteKeysDrawer.open) refreshRemoteKeys();
    });
  }
  if (btnRefreshKeys) {
    btnRefreshKeys.addEventListener("click", () => refreshRemoteKeys());
  }
  initStandaloneAndUploadUi();
  initControlPanel();
  initCameraPanel();
  pollLoopStep().finally(() => {
    scheduleNextPoll();
  });

  // Calm 1s monotonic countdown & elapsed interpolation between server polls (active Run only)
  setInterval(() => {
    if (!isUiVisible()) return;
    if (!state.lastStatus || state.lastStatus?.machine?.state !== "Run") return;
    const elapsedSec = (performance.now() - state.lastPollMonoMs) / 1000;
    const liveDelta = computeLiveDeltaSec(state.lastStatus, elapsedSec);
    if (liveDelta > 0) {
      const timings = resolveMonotonicTimings(state.lastStatus, liveDelta);
      renderHeroAndTelemetry(state.lastStatus, liveDelta, timings);
      renderTimelineAndSegments(state.lastStatus, liveDelta, timings);
    }
  }, 1000);
}

async function refreshRemoteKeys() {
  const remoteKeysList = document.querySelector?.('[data-role="remote-keys-list"]');
  const remoteTlsMeta = document.querySelector?.('[data-role="remote-tls-meta"]');
  if (!remoteKeysList || !remoteTlsMeta) return;
  try {
    const res = await fetch("/api/monitor/auth/keys", { cache: "no-store" });
    if (!res.ok) {
      remoteTlsMeta.textContent = "Key management is only available on local LAN connections.";
      remoteKeysList.innerHTML = "";
      return;
    }
    const data = await res.json();
    const fp = String(data.tls_fingerprint_sha256 || "");
    const shortFp = fp ? `${fp.slice(0, 16)}…${fp.slice(-8)}` : "pending";
    remoteTlsMeta.textContent = `TLS Port: ${data.tls_port || 8443} | Cert SHA-256: ${shortFp}`;
    const keys = Array.isArray(data.keys) ? data.keys : [];
    if (keys.length === 0) {
      remoteKeysList.innerHTML = `<div style="opacity:0.75;">No paired devices yet. Connect the Android app on local Wi-Fi to pair automatically.</div>`;
      return;
    }
    remoteKeysList.innerHTML = keys
      .map((k) => {
        const kid = String(k.key_id || "");
        const lbl = String(k.label || "Device").replace(/[<>&"]/g, "");
        const lastUsed = k.last_used_at ? String(k.last_used_at).slice(0, 19).replace("T", " ") : "Never";
        return `<div style="display:flex; align-items:center; justify-content:space-between; gap:8px; padding:6px 8px; border:1px solid var(--border); border-radius:6px;">
          <div><strong>${lbl}</strong> <span style="font-family:var(--font-mono); opacity:0.7;">(${kid})</span><br><span style="font-size:11px; opacity:0.7;">Last remote auth: ${lastUsed}</span></div>
          <button type="button" class="btn btn-sm btn-danger" data-revoke-key="${kid}">Revoke</button>
        </div>`;
      })
      .join("");
    remoteKeysList.querySelectorAll("[data-revoke-key]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const kid = btn.getAttribute("data-revoke-key");
        if (!kid) return;
        await fetch(`/api/monitor/auth/keys/${encodeURIComponent(kid)}`, { method: "DELETE" });
        refreshRemoteKeys();
      });
    });
  } catch (err) {
    remoteTlsMeta.textContent = `Failed to load keys: ${err?.message || err}`;
  }
}

// ----------------------------------------------------------------------------
// Optional Collapsible Enclosure Camera (OFF by default; releases :82 on hide)
// ----------------------------------------------------------------------------
function getRemoteAuthToken() {
  try {
    const search =
      typeof window !== "undefined" && window && window.location && window.location.search
        ? String(window.location.search)
        : "";
    if (!search) return "";
    if (typeof URLSearchParams === "function") {
      return String(new URLSearchParams(search).get("token") || "").trim();
    }
    const m = search.match(/[?&]token=([^&#]+)/);
    return m ? decodeURIComponent(m[1]).trim() : "";
  } catch (_) {
    return "";
  }
}

const CAM_ZOOM_MIN = 1.0;
const CAM_ZOOM_MAX = 4.0;
const CAM_ZOOM_DEFAULT = 2.0;
const CAM_ZOOM_STEP = 0.5;

function clampCamZoom(z) {
  const num = Number(z);
  if (!Number.isFinite(num) || num <= CAM_ZOOM_MIN + 0.02) return CAM_ZOOM_MIN;
  return Math.min(CAM_ZOOM_MAX, Math.round(num * 100) / 100);
}

function clampCamPan(v) {
  const num = Number(v);
  if (!Number.isFinite(num)) return 0.0;
  return Math.max(-1.0, Math.min(1.0, num));
}

function formatCamZoomLabel(z) {
  const val = clampCamZoom(z);
  const rounded = Math.round(val * 10) / 10;
  return Number.isInteger(rounded) ? `${rounded}×` : `${rounded.toFixed(1)}×`;
}

function persistCameraViewport() {
  try {
    localStorage.setItem("z1_monitor_cam_zoom", state.camZoom > 1.01 ? String(state.camZoom) : "0");
    localStorage.setItem(
      "z1_monitor_cam_pan",
      JSON.stringify({ x: Math.round(state.camPanX * 1000) / 1000, y: Math.round(state.camPanY * 1000) / 1000 })
    );
  } catch (_) {}
}

function applyCameraTransform(smooth = false) {
  const imgEl = queryRole("cam-stream-img");
  const stageEl = queryRole("cam-stage");
  const isZoomed = state.camZoom > 1.01;
  if (stageEl) {
    stageEl.classList?.toggle?.("cam-stage-zoomed", isZoomed);
    if (state.camWidth > 0 && state.camHeight > 0 && stageEl.style) {
      stageEl.style.aspectRatio = `${state.camWidth} / ${state.camHeight}`;
    }
  }
  if (!imgEl || !imgEl.style) return;
  imgEl.classList?.toggle?.("cam-stream-smooth", Boolean(smooth));
  if (!isZoomed) {
    imgEl.style.transform = "";
    return;
  }
  const maxPct = (state.camZoom - 1.0) * 50.0;
  const txPct = -state.camPanX * maxPct;
  const tyPct = -state.camPanY * maxPct;
  imgEl.style.transform = `translate3d(${txPct.toFixed(3)}%, ${tyPct.toFixed(3)}%, 0) scale(${state.camZoom.toFixed(4)})`;
}

function setCameraViewport(zoom, panX, panY, { persist = true, smooth = false, render = true } = {}) {
  const nextZoom = clampCamZoom(zoom);
  state.camZoom = nextZoom;
  state.camZoom2x = nextZoom > 1.01;
  if (nextZoom <= 1.01) {
    state.camPanX = 0.0;
    state.camPanY = 0.0;
  } else {
    state.camPanX = clampCamPan(panX);
    state.camPanY = clampCamPan(panY);
  }
  applyCameraTransform(smooth);
  if (persist) {
    persistCameraViewport();
  }
  if (render) {
    renderCameraViewportControls();
  }
}

function zoomCameraFromBaseline(
  baseZoom,
  basePanX,
  basePanY,
  nextZoomRaw,
  focalFx,
  focalFy,
  { targetFx = focalFx, targetFy = focalFy, persist = false, smooth = false, render = true } = {}
) {
  const z1 = clampCamZoom(baseZoom);
  const z2 = clampCamZoom(nextZoomRaw);
  const max1 = (z1 - 1.0) * 0.5;
  const tx1 = -clampCamPan(basePanX) * max1;
  const ty1 = -clampCamPan(basePanY) * max1;
  const u = (focalFx - tx1) / z1;
  const v = (focalFy - ty1) / z1;
  const tx2 = targetFx - u * z2;
  const ty2 = targetFy - v * z2;
  const max2 = (z2 - 1.0) * 0.5;
  if (max2 <= 1e-4) {
    setCameraViewport(CAM_ZOOM_MIN, 0.0, 0.0, { persist, smooth, render });
    return;
  }
  setCameraViewport(z2, -tx2 / max2, -ty2 / max2, { persist, smooth, render });
}

function panCameraByPixels(dxPx, dyPx, stageW, stageH, { persist = false } = {}) {
  if (state.camZoom <= 1.01 || stageW <= 0 || stageH <= 0) return;
  const maxShift = (state.camZoom - 1.0) * 0.5;
  const tx = -state.camPanX * maxShift + dxPx / stageW;
  const ty = -state.camPanY * maxShift + dyPx / stageH;
  setCameraViewport(state.camZoom, -tx / maxShift, -ty / maxShift, {
    persist,
    smooth: false,
    render: false,
  });
}

function panCameraByStep(dirX, dirY) {
  if (state.camZoom <= 1.01) return;
  const step = Math.max(0.12, Math.min(0.45, 0.25 / Math.max(0.25, (state.camZoom - 1.0) * 0.5)));
  setCameraViewport(state.camZoom, state.camPanX + dirX * step, state.camPanY + dirY * step, {
    persist: true,
    smooth: true,
    render: true,
  });
}

function getStageFocalPoint(stageEl, clientX, clientY) {
  if (!stageEl || typeof stageEl.getBoundingClientRect !== "function") {
    return { fx: 0, fy: 0, width: 1, height: 1 };
  }
  const rect = stageEl.getBoundingClientRect();
  const w = Math.max(1, rect.width);
  const h = Math.max(1, rect.height);
  return {
    fx: (clientX - rect.left) / w - 0.5,
    fy: (clientY - rect.top) / h - 0.5,
    width: w,
    height: h,
  };
}

function renderCameraViewportControls() {
  const btnZoom = queryRole("cam-btn-zoom");
  const panToolbar = queryRole("cam-pan-toolbar");
  const zoomReadout = queryRole("cam-zoom-readout");
  const btnZoomIn = queryRole("cam-zoom-in");
  const btnZoomOut = queryRole("cam-zoom-out");
  const btnCenter = queryRole("cam-pan-center");
  const btnLeft = queryRole("cam-pan-left");
  const btnRight = queryRole("cam-pan-right");
  const btnUp = queryRole("cam-pan-up");
  const btnDown = queryRole("cam-pan-down");

  const isZoomed = state.camZoom > 1.01;
  const label = formatCamZoomLabel(state.camZoom);

  if (btnZoom) {
    btnZoom.textContent = `🔍 Zoom: ${label}`;
    btnZoom.classList?.toggle?.("btn-toggle-active", isZoomed);
    btnZoom.setAttribute?.("aria-pressed", isZoomed ? "true" : "false");
  }
  if (panToolbar) {
    panToolbar.hidden = !state.camEnabled || !isZoomed;
  }
  if (zoomReadout) {
    zoomReadout.textContent = `${state.camZoom.toFixed(1)}×`;
  }
  if (btnZoomIn) {
    btnZoomIn.disabled = state.camZoom >= CAM_ZOOM_MAX - 0.01;
  }
  if (btnZoomOut) {
    btnZoomOut.disabled = !isZoomed;
  }
  if (btnCenter) {
    btnCenter.disabled = !isZoomed || (Math.abs(state.camPanX) < 0.01 && Math.abs(state.camPanY) < 0.01);
  }
  if (btnLeft) btnLeft.disabled = !isZoomed || state.camPanX <= -0.995;
  if (btnRight) btnRight.disabled = !isZoomed || state.camPanX >= 0.995;
  if (btnUp) btnUp.disabled = !isZoomed || state.camPanY <= -0.995;
  if (btnDown) btnDown.disabled = !isZoomed || state.camPanY >= 0.995;
}

function buildCameraStreamUrl() {
  const enhance = state.camEnhance ? 1 : 0;
  // q=0 enables zero-copy raw JPEG passthrough when anti-glare is OFF; q=82 preserves sharp detail when ON
  const quality = enhance ? 82 : 0;
  let url = `/api/monitor/camera/stream?w=0&h=0&q=${quality}&fps=12&enhance=${enhance}`;
  const token = getRemoteAuthToken();
  if (token) {
    url += `&token=${encodeURIComponent(token)}`;
  }
  state.camStreamNonce += 1;
  url += `&_t=${Date.now()}_${state.camStreamNonce}`;
  return url;
}

function buildCameraStatusUrl() {
  const token = getRemoteAuthToken();
  return token
    ? `/api/monitor/camera/status?token=${encodeURIComponent(token)}`
    : "/api/monitor/camera/status";
}

function renderCameraUi() {
  const bodyEl = queryRole("cam-body");
  const controlsEl = queryRole("cam-controls");
  const btnToggle = queryRole("cam-btn-toggle");
  const btnEnhance = queryRole("cam-btn-enhance");
  const pillEl = queryRole("cam-status-pill");
  const overlayEl = queryRole("cam-overlay");
  const overlayTextEl = queryRole("cam-overlay-text");
  const imgEl = queryRole("cam-stream-img");

  if (bodyEl) bodyEl.hidden = !state.camEnabled;
  if (controlsEl) controlsEl.hidden = !state.camEnabled;

  if (btnToggle) {
    btnToggle.textContent = state.camEnabled ? "✕ Hide Camera" : "▶ Show Camera";
    btnToggle.classList?.toggle?.("btn-primary", !state.camEnabled);
    btnToggle.setAttribute?.("aria-expanded", state.camEnabled ? "true" : "false");
  }

  if (btnEnhance) {
    btnEnhance.textContent = state.camEnhance ? "☀ Anti-Glare: ON" : "☀ Anti-Glare: OFF";
    btnEnhance.classList?.toggle?.("btn-toggle-active", state.camEnhance);
    btnEnhance.setAttribute?.("aria-pressed", state.camEnhance ? "true" : "false");
  }

  renderCameraViewportControls();
  applyCameraTransform(false);
  renderLightButtons(state.lastStatus);

  if (pillEl) {
    pillEl.className = "cam-status-pill";
    if (!state.camEnabled || state.camStreamState === "off") {
      pillEl.classList.add("cam-status-off");
      pillEl.textContent = "Off";
    } else if (state.camStreamState === "live") {
      pillEl.classList.add("cam-status-live");
      const dims = state.camWidth > 0 && state.camHeight > 0 ? ` · ${state.camWidth}×${state.camHeight}` : "";
      pillEl.textContent = `Live${dims}`;
    } else if (state.camStreamState === "unavailable") {
      pillEl.classList.add("cam-status-unavailable");
      pillEl.textContent = "Unavailable";
    } else {
      pillEl.classList.add("cam-status-connecting");
      pillEl.textContent = "Connecting…";
    }
  }

  const showLiveImg = state.camEnabled && state.camStreamState === "live";
  if (imgEl) {
    imgEl.hidden = !showLiveImg;
  }
  if (overlayEl) {
    overlayEl.hidden = !state.camEnabled || showLiveImg;
  }
  if (overlayTextEl) {
    if (state.camStreamState === "unavailable") {
      overlayTextEl.textContent = state.camLastError
        ? `Camera unavailable (${state.camLastError}) — retrying…`
        : "Camera unavailable — retrying…";
    } else {
      overlayTextEl.textContent = "Connecting to enclosure camera…";
    }
  }
}

async function pollCameraStatusOnce() {
  if (!state.camEnabled || !isUiVisible()) return;
  try {
    const res = await fetch(buildCameraStatusUrl(), { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json().catch(() => null);
    if (!data || !state.camEnabled) return;
    if (Number(data.width) > 0 && Number(data.height) > 0 && state.camWidth === 0) {
      state.camWidth = Number(data.width);
      state.camHeight = Number(data.height);
    }
    state.camLastError = String(data.last_error || "").trim();
    renderCameraUi();
  } catch (_) {
    // ignore transient status poll errors
  }
}

function stopCameraStream(resetToOff = true) {
  if (state.camRetryTimerId !== null) {
    clearTimeout(state.camRetryTimerId);
    state.camRetryTimerId = null;
  }
  if (state.camStatusTimerId !== null) {
    clearInterval(state.camStatusTimerId);
    state.camStatusTimerId = null;
  }
  const imgEl = queryRole("cam-stream-img");
  if (imgEl) {
    imgEl.src = "";
    imgEl.removeAttribute?.("src");
    imgEl.hidden = true;
  }
  if (resetToOff) {
    state.camStreamState = "off";
    state.camLastError = "";
  } else if (state.camEnabled) {
    state.camStreamState = "connecting";
  }
  renderCameraUi();
}

function startCameraStream({ keepVisible = false } = {}) {
  if (state.camRetryTimerId !== null) {
    clearTimeout(state.camRetryTimerId);
    state.camRetryTimerId = null;
  }
  if (!state.camEnabled || !isUiVisible()) {
    stopCameraStream(!state.camEnabled);
    return;
  }
  const imgEl = queryRole("cam-stream-img");
  if (!imgEl) return;

  if (!keepVisible || state.camStreamState !== "live") {
    state.camStreamState = "connecting";
  }
  state.camLastError = "";
  renderCameraUi();

  imgEl.src = buildCameraStreamUrl();
  pollCameraStatusOnce();
  if (state.camStatusTimerId === null) {
    state.camStatusTimerId = setInterval(() => {
      if (!state.camEnabled || !isUiVisible()) {
        stopCameraStream(!state.camEnabled);
        return;
      }
      pollCameraStatusOnce();
    }, 5000);
  }
}

function setCameraEnabled(enabled) {
  state.camEnabled = Boolean(enabled);
  if (state.camEnabled) {
    startCameraStream();
  } else {
    stopCameraStream(true);
  }
}

function bindCameraStageInteractions(stageEl) {
  if (!stageEl || typeof stageEl.addEventListener !== "function") return;

  // --- Desktop mouse drag-to-pan, double-click zoom, & wheel zoom ---
  let mouseDragging = false;
  let mouseLastX = 0;
  let mouseLastY = 0;

  stageEl.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || state.camZoom <= 1.01) return;
    e.preventDefault();
    mouseDragging = true;
    mouseLastX = e.clientX;
    mouseLastY = e.clientY;
    stageEl.classList?.add?.("cam-stage-dragging");
  });

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("mousemove", (e) => {
      if (!mouseDragging) return;
      const rect = stageEl.getBoundingClientRect?.();
      if (!rect) return;
      const dx = e.clientX - mouseLastX;
      const dy = e.clientY - mouseLastY;
      mouseLastX = e.clientX;
      mouseLastY = e.clientY;
      panCameraByPixels(dx, dy, rect.width, rect.height, { persist: false });
    });

    window.addEventListener("mouseup", () => {
      if (!mouseDragging) return;
      mouseDragging = false;
      stageEl.classList?.remove?.("cam-stage-dragging");
      persistCameraViewport();
      renderCameraViewportControls();
    });
  }

  stageEl.addEventListener("dblclick", (e) => {
    if (!state.camEnabled || state.camStreamState !== "live") return;
    e.preventDefault();
    if (state.camZoom > 1.01) {
      setCameraViewport(CAM_ZOOM_MIN, 0.0, 0.0, { persist: true, smooth: true, render: true });
    } else {
      const { fx, fy } = getStageFocalPoint(stageEl, e.clientX, e.clientY);
      zoomCameraFromBaseline(1.0, 0.0, 0.0, CAM_ZOOM_DEFAULT, fx, fy, {
        targetFx: fx,
        targetFy: fy,
        persist: true,
        smooth: true,
        render: true,
      });
    }
  });

  stageEl.addEventListener(
    "wheel",
    (e) => {
      if (!state.camEnabled || state.camStreamState !== "live") return;
      // Only intercept wheel when already zoomed or Ctrl-wheeling so normal page scroll is never trapped at 1x
      if (state.camZoom <= 1.01 && !e.ctrlKey) return;
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.18 : 1.0 / 1.18;
      const nextZoom = clampCamZoom(state.camZoom * factor);
      const { fx, fy } = getStageFocalPoint(stageEl, e.clientX, e.clientY);
      zoomCameraFromBaseline(state.camZoom, state.camPanX, state.camPanY, nextZoom, fx, fy, {
        targetFx: fx,
        targetFy: fy,
        persist: true,
        smooth: false,
        render: true,
      });
    },
    { passive: false }
  );

  // --- Standard Mobile Touch: 2-finger pinch-to-zoom, 1-finger drag-to-pan, double-tap ---
  let touchMode = "none"; // "none" | "pan" | "pinch"
  let touchLastX = 0;
  let touchLastY = 0;
  let pinchStartDist = 1;
  let pinchStartZoom = 1;
  let pinchStartPanX = 0;
  let pinchStartPanY = 0;
  let pinchStartFx = 0;
  let pinchStartFy = 0;
  let lastTapTime = 0;
  let lastTapX = 0;
  let lastTapY = 0;

  function touchDistance(t0, t1) {
    return Math.hypot(t1.clientX - t0.clientX, t1.clientY - t0.clientY);
  }

  function touchMidpoint(t0, t1) {
    return { x: (t0.clientX + t1.clientX) * 0.5, y: (t0.clientY + t1.clientY) * 0.5 };
  }

  stageEl.addEventListener(
    "touchstart",
    (e) => {
      if (!state.camEnabled || state.camStreamState !== "live") return;
      const touches = e.touches;
      if (!touches || touches.length === 0) return;

      if (touches.length === 2) {
        e.preventDefault();
        const mid = touchMidpoint(touches[0], touches[1]);
        const focal = getStageFocalPoint(stageEl, mid.x, mid.y);
        pinchStartDist = Math.max(10, touchDistance(touches[0], touches[1]));
        pinchStartZoom = state.camZoom;
        pinchStartPanX = state.camPanX;
        pinchStartPanY = state.camPanY;
        pinchStartFx = focal.fx;
        pinchStartFy = focal.fy;
        touchMode = "pinch";
        lastTapTime = 0;
        return;
      }

      if (touches.length === 1) {
        const t = touches[0];
        const now = Date.now();
        const dt = now - lastTapTime;
        const dist = Math.hypot(t.clientX - lastTapX, t.clientY - lastTapY);
        if (dt > 0 && dt < 300 && dist < 30) {
          e.preventDefault();
          lastTapTime = 0;
          touchMode = "none";
          if (state.camZoom > 1.01) {
            setCameraViewport(CAM_ZOOM_MIN, 0.0, 0.0, { persist: true, smooth: true, render: true });
          } else {
            const { fx, fy } = getStageFocalPoint(stageEl, t.clientX, t.clientY);
            zoomCameraFromBaseline(1.0, 0.0, 0.0, CAM_ZOOM_DEFAULT, fx, fy, {
              targetFx: fx,
              targetFy: fy,
              persist: true,
              smooth: true,
              render: true,
            });
          }
          return;
        }
        lastTapTime = now;
        lastTapX = t.clientX;
        lastTapY = t.clientY;

        if (state.camZoom > 1.01) {
          e.preventDefault();
          touchMode = "pan";
          touchLastX = t.clientX;
          touchLastY = t.clientY;
        } else {
          touchMode = "none";
        }
      }
    },
    { passive: false }
  );

  stageEl.addEventListener(
    "touchmove",
    (e) => {
      const touches = e.touches;
      if (!touches || touches.length === 0) return;

      if (touchMode === "pinch" && touches.length === 2) {
        e.preventDefault();
        const curDist = touchDistance(touches[0], touches[1]);
        const mid = touchMidpoint(touches[0], touches[1]);
        const focal = getStageFocalPoint(stageEl, mid.x, mid.y);
        const nextZoom = clampCamZoom(pinchStartZoom * (curDist / pinchStartDist));
        zoomCameraFromBaseline(
          pinchStartZoom,
          pinchStartPanX,
          pinchStartPanY,
          nextZoom,
          pinchStartFx,
          pinchStartFy,
          {
            targetFx: focal.fx,
            targetFy: focal.fy,
            persist: false,
            smooth: false,
            render: true,
          }
        );
        return;
      }

      if (touchMode === "pan" && touches.length === 1 && state.camZoom > 1.01) {
        e.preventDefault();
        const t = touches[0];
        const rect = stageEl.getBoundingClientRect?.();
        if (!rect) return;
        const dx = t.clientX - touchLastX;
        const dy = t.clientY - touchLastY;
        touchLastX = t.clientX;
        touchLastY = t.clientY;
        if (Math.abs(dx) > 4 || Math.abs(dy) > 4) {
          lastTapTime = 0;
        }
        panCameraByPixels(dx, dy, rect.width, rect.height, { persist: false });
      }
    },
    { passive: false }
  );

  const handleTouchEnd = (e) => {
    const remaining = e.touches ? e.touches.length : 0;
    if (remaining === 1 && state.camZoom > 1.01) {
      // Smoothly transition from 2-finger pinch to 1-finger pan without jumping
      touchMode = "pan";
      touchLastX = e.touches[0].clientX;
      touchLastY = e.touches[0].clientY;
      return;
    }
    if (remaining === 0 && touchMode !== "none") {
      touchMode = "none";
      persistCameraViewport();
      renderCameraViewportControls();
    }
  };

  stageEl.addEventListener("touchend", handleTouchEnd, { passive: true });
  stageEl.addEventListener("touchcancel", handleTouchEnd, { passive: true });
}

function initCameraPanel() {
  try {
    state.camEnhance = localStorage.getItem("z1_monitor_cam_enhance") === "1";
    const savedZoom = localStorage.getItem("z1_monitor_cam_zoom");
    if (savedZoom === "1") {
      // Backward compatibility with legacy boolean 2x flag
      state.camZoom = CAM_ZOOM_DEFAULT;
    } else if (savedZoom && savedZoom !== "0") {
      state.camZoom = clampCamZoom(parseFloat(savedZoom));
    } else {
      state.camZoom = CAM_ZOOM_MIN;
    }
    state.camZoom2x = state.camZoom > 1.01;
    const savedPan = localStorage.getItem("z1_monitor_cam_pan");
    if (savedPan && state.camZoom > 1.01) {
      const parsed = JSON.parse(savedPan);
      state.camPanX = clampCamPan(parsed?.x);
      state.camPanY = clampCamPan(parsed?.y);
    } else {
      state.camPanX = 0.0;
      state.camPanY = 0.0;
    }
  } catch (_) {}

  // Always start collapsed / OFF on page load so :82/ws_video stays idle until enabled
  state.camEnabled = false;
  state.camStreamState = "off";

  const btnToggle = queryRole("cam-btn-toggle");
  const btnEnhance = queryRole("cam-btn-enhance");
  const btnZoom = queryRole("cam-btn-zoom");
  const stageEl = queryRole("cam-stage");
  const imgEl = queryRole("cam-stream-img");

  const btnPanLeft = queryRole("cam-pan-left");
  const btnPanRight = queryRole("cam-pan-right");
  const btnPanUp = queryRole("cam-pan-up");
  const btnPanDown = queryRole("cam-pan-down");
  const btnPanCenter = queryRole("cam-pan-center");
  const btnZoomIn = queryRole("cam-zoom-in");
  const btnZoomOut = queryRole("cam-zoom-out");
  const btnZoomReset = queryRole("cam-zoom-reset");

  if (btnToggle) {
    btnToggle.addEventListener("click", () => {
      setCameraEnabled(!state.camEnabled);
    });
  }

  queryRole("cam-btn-light")?.addEventListener("click", () => {
    toggleMachineLightAction();
  });

  if (btnEnhance) {
    btnEnhance.addEventListener("click", () => {
      state.camEnhance = !state.camEnhance;
      try {
        localStorage.setItem("z1_monitor_cam_enhance", state.camEnhance ? "1" : "0");
      } catch (_) {}
      renderCameraUi();
      if (state.camEnabled && isUiVisible()) {
        startCameraStream({ keepVisible: true });
      }
    });
  }

  if (btnZoom) {
    btnZoom.addEventListener("click", () => {
      if (state.camZoom > 1.01) {
        setCameraViewport(CAM_ZOOM_MIN, 0.0, 0.0, { persist: true, smooth: true, render: true });
      } else {
        setCameraViewport(CAM_ZOOM_DEFAULT, 0.0, 0.0, { persist: true, smooth: true, render: true });
      }
    });
  }

  // Bind desktop pan buttons with single-click + smooth press-and-hold repeat
  const bindHoldPan = (el, dx, dy) => {
    if (!el || typeof el.addEventListener !== "function") return;
    let holdTimer = null;
    const stopHold = () => {
      if (holdTimer !== null) {
        clearInterval(holdTimer);
        holdTimer = null;
      }
    };
    el.addEventListener("click", () => panCameraByStep(dx, dy));
    el.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      stopHold();
      holdTimer = setInterval(() => panCameraByStep(dx, dy), 160);
    });
    el.addEventListener("mouseup", stopHold);
    el.addEventListener("mouseleave", stopHold);
    el.addEventListener("blur", stopHold);
  };

  bindHoldPan(btnPanLeft, -1, 0);
  bindHoldPan(btnPanRight, 1, 0);
  bindHoldPan(btnPanUp, 0, -1);
  bindHoldPan(btnPanDown, 0, 1);

  if (btnPanCenter) {
    btnPanCenter.addEventListener("click", () => {
      setCameraViewport(state.camZoom, 0.0, 0.0, { persist: true, smooth: true, render: true });
    });
  }

  if (btnZoomIn) {
    btnZoomIn.addEventListener("click", () => {
      const next = clampCamZoom(Math.round((state.camZoom + CAM_ZOOM_STEP) * 2) / 2);
      setCameraViewport(next, state.camPanX, state.camPanY, { persist: true, smooth: true, render: true });
    });
  }

  if (btnZoomOut) {
    btnZoomOut.addEventListener("click", () => {
      const next = clampCamZoom(Math.round((state.camZoom - CAM_ZOOM_STEP) * 2) / 2);
      setCameraViewport(next, state.camPanX, state.camPanY, { persist: true, smooth: true, render: true });
    });
  }

  if (btnZoomReset) {
    btnZoomReset.addEventListener("click", () => {
      setCameraViewport(CAM_ZOOM_MIN, 0.0, 0.0, { persist: true, smooth: true, render: true });
    });
  }

  bindCameraStageInteractions(stageEl);

  if (imgEl) {
    imgEl.addEventListener("load", () => {
      if (!state.camEnabled || !isUiVisible()) {
        stopCameraStream(!state.camEnabled);
        return;
      }
      if (state.camRetryTimerId !== null) {
        clearTimeout(state.camRetryTimerId);
        state.camRetryTimerId = null;
      }
      if (imgEl.naturalWidth > 0 && imgEl.naturalHeight > 0) {
        state.camWidth = imgEl.naturalWidth;
        state.camHeight = imgEl.naturalHeight;
      }
      state.camStreamState = "live";
      state.camLastError = "";
      renderCameraUi();
    });

    imgEl.addEventListener("error", () => {
      const currentSrc = imgEl.getAttribute?.("src") || "";
      if (!state.camEnabled || !isUiVisible() || !currentSrc) {
        return;
      }
      imgEl.src = "";
      imgEl.removeAttribute?.("src");
      imgEl.hidden = true;
      state.camStreamState = "unavailable";
      renderCameraUi();
      pollCameraStatusOnce();
      if (state.camRetryTimerId !== null) {
        clearTimeout(state.camRetryTimerId);
      }
      state.camRetryTimerId = setTimeout(() => {
        state.camRetryTimerId = null;
        if (state.camEnabled && isUiVisible()) {
          startCameraStream();
        }
      }, 3500);
    });
  }

  renderCameraUi();
}

// ----------------------------------------------------------------------------
// Live CNC Machine Control & Jog / Movement Control Panel
// ----------------------------------------------------------------------------
function ctrlIsPausedState(stateStr, waitingNow = false) {
  if (waitingNow) return true;
  const stLow = String(stateStr || "").trim().toLowerCase();
  return stLow === "hold" || stLow === "pause" || stLow === "tool" || stLow === "door" || stLow === "wait";
}

function ctrlCanJog(status) {
  const conn = status?.connection || {};
  const mach = status?.machine || {};
  const isActive = Boolean(conn.connected || conn.mode === "demo");
  if (!isActive) return false;
  if (typeof status?.jog_ok === "boolean") {
    return status.jog_ok;
  }
  const stLow = String(mach.state || "").trim().toLowerCase();
  if (Number(mach.rpm || 0) >= 10) return false;
  return stLow === "idle" || stLow === "check" || stLow === "jog" || stLow === "hold" || stLow === "pause";
}

function showControlToast(message, tone = "info", durationMs = 2600) {
  const toastEl = queryRole("ctrl-toast");
  if (!toastEl) return;
  if (state.ctrlToastTimerId !== null) {
    clearTimeout(state.ctrlToastTimerId);
    state.ctrlToastTimerId = null;
  }
  toastEl.textContent = String(message || "");
  toastEl.className = `ctrl-toast ctrl-toast-${tone}`;
  toastEl.hidden = !message;
  if (message && durationMs > 0) {
    state.ctrlToastTimerId = setTimeout(() => {
      state.ctrlToastTimerId = null;
      const el = queryRole("ctrl-toast");
      if (el) el.hidden = true;
    }, durationMs);
  }
}

function scheduleControlFastPoll(delayMs = 280) {
  if (state.ctrlFastPollTimerId !== null) {
    clearTimeout(state.ctrlFastPollTimerId);
    state.ctrlFastPollTimerId = null;
  }
  if (Array.isArray(state.ctrlFollowUpTimerIds)) {
    for (const tid of state.ctrlFollowUpTimerIds) clearTimeout(tid);
  }
  state.ctrlFollowUpTimerIds = [];
  const delays = [delayMs, 1800, 3800];
  delays.forEach((ms, idx) => {
    const tid = setTimeout(() => {
      if (idx === 0) state.ctrlFastPollTimerId = null;
      if (isUiVisible()) {
        pollLoopStep().finally(() => {
          scheduleNextPoll();
        });
      }
    }, ms);
    if (idx === 0) state.ctrlFastPollTimerId = tid;
    state.ctrlFollowUpTimerIds.push(tid);
  });
}

async function postMachineAction(payload, options = {}) {
  if (state.standaloneMode) {
    const backend = ensureStandaloneBackend();
    if (backend) {
      try {
        const res = await backend.machineAction(payload);
        if (options.successMessage) {
          showControlToast(options.successMessage, "ok", 2200);
        }
        ingestStatus(backend.getStatus());
        return { ok: true, data: res };
      } catch (err) {
        const detail = String(err?.message || err);
        if (!options.silentError) showControlToast(detail, "error", 3500);
        return { ok: false, detail, status: 409 };
      }
    }
  }
  const headers = buildAuthHeaders({
    "Content-Type": "application/json",
    "Cache-Control": "no-store",
  });
  try {
    const res = await fetch(resolveApiUrl("/api/monitor/machine-action"), {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = String(data?.detail || data?.message || `HTTP ${res.status}`);
      if (!options.silentError) {
        showControlToast(detail, "error", 3500);
      }
      return { ok: false, detail, status: res.status };
    }
    if (options.successMessage) {
      showControlToast(options.successMessage, "ok", 2200);
    }
    if (options.refresh !== false) {
      scheduleControlFastPoll(options.refreshDelayMs ?? 280);
    }
    return { ok: true, data };
  } catch (err) {
    const msg = `Request failed: ${err?.message || err}`;
    if (!options.silentError) {
      showControlToast(msg, "error", 3500);
    }
    return { ok: false, detail: msg, status: 0 };
  }
}

async function postScheduledPause(payload, options = {}) {
  const headers = buildAuthHeaders({
    "Content-Type": "application/json",
    "Cache-Control": "no-store",
  });
  try {
    const res = await fetch(resolveApiUrl("/api/monitor/scheduled-pause"), {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = String(data?.detail || data?.message || `HTTP ${res.status}`);
      if (!options.silentError) {
        showControlToast(detail, "error", 3500);
      }
      return { ok: false, detail, status: res.status };
    }
    if (data && data.machine && data.job) {
      ingestStatus(data);
    } else {
      scheduleControlFastPoll(200);
    }
    const armedNow = Boolean(data?.enabled);
    const opName = data?.segment_name ? ` after ${data.segment_name}` : "";
    const msg =
      options.successMessage ||
      (armedNow ? `Scheduled pause armed${opName}` : `Scheduled pause cleared${opName}`);
    showControlToast(msg, "ok", 2200);
    return { ok: true, data };
  } catch (err) {
    const msg = `Request failed: ${err?.message || err}`;
    if (!options.silentError) {
      showControlToast(msg, "error", 3500);
    }
    return { ok: false, detail: msg, status: 0 };
  }
}

async function confirmToolChangeAction() {
  const isDemo = state.lastStatus?.connection?.mode === "demo";
  if (isDemo || state.standaloneMode) {
    return postMachineAction(
      { action: "confirm_tool_change" },
      { successMessage: isDemo ? "Tool change confirmed (demo resumed)" : "Tool change confirmed — resuming machine" }
    );
  }
  const headers = buildAuthHeaders({
    "Content-Type": "application/json",
    "Cache-Control": "no-store",
  });
  try {
    const res = await fetch(resolveApiUrl("/api/z1/tool-change/confirm"), {
      method: "POST",
      headers,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = String(data?.detail || data?.error || data?.message || `HTTP ${res.status}`);
      showControlToast(detail, "error", 3800);
      return { ok: false, detail, status: res.status };
    }
    showControlToast("Tool change confirmed — resuming machine", "ok", 2600);
    scheduleControlFastPoll(280);
    return { ok: true, data };
  } catch (err) {
    const msg = `Tool change confirm failed: ${err?.message || err}`;
    showControlToast(msg, "error", 3800);
    return { ok: false, detail: msg, status: 0 };
  }
}

function clearAbortArmState() {
  state.ctrlAbortArmedUntilMs = 0;
  if (state.ctrlAbortArmTimerId !== null) {
    clearTimeout(state.ctrlAbortArmTimerId);
    state.ctrlAbortArmTimerId = null;
  }
  if (state.ctrlAbortHoldRafId !== null) {
    cancelAnimationFrame(state.ctrlAbortHoldRafId);
    state.ctrlAbortHoldRafId = null;
  }
  state.ctrlAbortHoldStartMs = 0;
  const fillEl = queryRole("ctrl-abort-fill");
  if (fillEl) fillEl.style.width = "0%";
}

function syncAbortButtonUi() {
  const btn = queryRole("ctrl-btn-abort");
  const lbl = queryRole("ctrl-abort-label");
  const sub = queryRole("ctrl-abort-sub");
  const modeBtn = queryRole("ctrl-btn-abort-mode");
  if (modeBtn) {
    modeBtn.textContent = state.ctrlAbortHoldMode
      ? "🛡 Abort Guard: Hold 1.5s"
      : "🛡 Abort Guard: 2× Tap";
  }
  if (!btn || !lbl || !sub) return;
  const now = performance.now();
  const isArmed = !state.ctrlAbortHoldMode && state.ctrlAbortArmedUntilMs > now;
  const isHolding = state.ctrlAbortHoldMode && state.ctrlAbortHoldStartMs > 0;
  btn.classList?.toggle?.("is-armed", isArmed || isHolding);
  if (isHolding) {
    lbl.textContent = "HOLDING…";
    sub.textContent = "Keep holding to abort";
  } else if (isArmed) {
    lbl.textContent = "CONFIRM ABORT?";
    sub.textContent = "Tap again within 3s";
  } else {
    lbl.textContent = "⏹ ABORT";
    sub.textContent = state.ctrlAbortHoldMode ? "Hold 1.5s to Stop" : "Tap 2× to Stop";
  }
}

function formatStepText(stepMm) {
  if (stepMm < 1) return `${stepMm.toFixed(1)} mm`;
  return `${Math.round(stepMm)} mm`;
}

function syncJogStepLabels() {
  const stepText = formatStepText(state.ctrlStepMm);
  const ymSub = queryRole("ctrl-dir-ym-sub");
  const ypSub = queryRole("ctrl-dir-yp-sub");
  const xmSub = queryRole("ctrl-dir-xm-sub");
  const xpSub = queryRole("ctrl-dir-xp-sub");
  const zpSub = queryRole("ctrl-dir-zp-sub");
  const zmSub = queryRole("ctrl-dir-zm-sub");
  if (ymSub) ymSub.textContent = `−${stepText} · Back`;
  if (ypSub) ypSub.textContent = `+${stepText} · Front`;
  if (xmSub) xmSub.textContent = `−${stepText}`;
  if (xpSub) xpSub.textContent = `+${stepText}`;
  if (zpSub) zpSub.textContent = `+${stepText}`;
  if (zmSub) zmSub.textContent = `−${stepText}`;

  const card = queryRole("ctrl-card");
  if (card?.querySelectorAll) {
    card.querySelectorAll("[data-jog-step]").forEach((btn) => {
      const val = Number(btn.getAttribute("data-jog-step"));
      btn.classList?.toggle?.("active", Math.abs(val - state.ctrlStepMm) < 0.01);
    });
  }
}

function syncGotoDrawerUi() {
  const drawer = queryRole("ctrl-goto-drawer");
  const hint = queryRole("ctrl-goto-hint");
  if (drawer) drawer.hidden = !state.ctrlGotoOpen;
  if (!drawer) return;
  drawer.querySelectorAll?.("[data-goto-axis]")?.forEach((btn) => {
    btn.classList?.toggle?.("active", btn.getAttribute("data-goto-axis") === state.ctrlGotoAxis);
  });
  drawer.querySelectorAll?.("[data-goto-mode]")?.forEach((btn) => {
    btn.classList?.toggle?.("active", btn.getAttribute("data-goto-mode") === state.ctrlGotoMode);
  });
  if (hint) {
    const axis = state.ctrlGotoAxis;
    hint.textContent =
      state.ctrlGotoMode === "abs"
        ? `Move ${axis} to absolute work coordinate (mm).`
        : `Move ${axis} relative by signed offset (+ or − mm, max ±50 mm).`;
  }
}

function openGotoForAxis(axis) {
  const cleanAxis = axis === "Y" || axis === "Z" ? axis : "X";
  state.ctrlMode = "jog";
  state.ctrlCollapsed = false;
  state.ctrlQuickMoveOpen = false;
  state.ctrlGotoOpen = true;
  state.ctrlGotoAxis = cleanAxis;
  renderControlPanel(state.lastStatus);
  syncGotoDrawerUi();
  syncQuickMoveDrawerUi();
  const input = queryRole("ctrl-goto-input");
  if (input) {
    if (state.ctrlGotoMode === "abs") {
      const wpos = Array.isArray(state.lastStatus?.machine?.wpos)
        ? state.lastStatus.machine.wpos
        : [0, 0, 0];
      const idx = cleanAxis === "X" ? 0 : cleanAxis === "Y" ? 1 : 2;
      input.value = Number(wpos[idx] || 0).toFixed(2);
    } else {
      input.value = "";
    }
    input.focus?.();
    input.select?.();
  }
}

async function submitGotoMove() {
  const input = queryRole("ctrl-goto-input");
  if (!input) return;
  const raw = Number(String(input.value || "").trim());
  if (!Number.isFinite(raw)) {
    showControlToast("Enter a valid number in mm.", "error");
    return;
  }
  const axis = state.ctrlGotoAxis;
  const axisKey = axis.toLowerCase();
  if (state.ctrlGotoMode === "abs") {
    const feed = axis === "Z" ? 600 : 1200;
    const payload = { action: "goto", [axisKey]: raw, feed };
    const res = await postMachineAction(payload, {
      successMessage: `Moving ${axis} to ${raw.toFixed(2)} mm`,
      refreshDelayMs: 320,
    });
    if (res.ok) {
      state.ctrlGotoOpen = false;
      syncGotoDrawerUi();
    }
  } else {
    if (Math.abs(raw) < 0.001) {
      showControlToast("Relative distance must be non-zero.", "error");
      return;
    }
    if (Math.abs(raw) > 50) {
      showControlToast("Relative jog step is capped at ±50 mm for safety.", "error");
      return;
    }
    const feed = axis === "Z" ? 500 : 1200;
    const payload = { action: "jog", [`d${axisKey}`]: raw, feed };
    const res = await postMachineAction(payload, {
      successMessage: `Jogging ${axis} ${raw >= 0 ? "+" : ""}${raw.toFixed(2)} mm`,
      refreshDelayMs: 320,
    });
    if (res.ok) {
      state.ctrlGotoOpen = false;
      syncGotoDrawerUi();
    }
  }
}

const QUICK_MOVE_LABELS = {
  clearance: "Clearance",
  work_origin: "Work Origin",
  anchor1: "Anchor 1",
  anchor2: "Anchor 2",
};

function syncQuickMoveDrawerUi() {
  const drawer = queryRole("ctrl-quick-move-drawer");
  const openBtn = queryRole("ctrl-btn-open-quick-move");
  if (drawer) drawer.hidden = !state.ctrlQuickMoveOpen;
  if (openBtn) {
    openBtn.classList?.toggle?.("active", state.ctrlQuickMoveOpen);
    openBtn.setAttribute?.("aria-expanded", state.ctrlQuickMoveOpen ? "true" : "false");
  }
}

async function submitQuickMove(target) {
  const cleanTarget = String(target || "").trim().toLowerCase();
  const label = QUICK_MOVE_LABELS[cleanTarget];
  if (!label) return;
  state.ctrlQuickMoveOpen = false;
  syncQuickMoveDrawerUi();
  if (!ctrlCanJog(state.lastStatus)) {
    const st = state.lastStatus?.machine?.state || "Offline";
    showControlToast(`Quick Move locked while machine is ${st}.`, "error");
    return;
  }
  await postMachineAction(
    { action: "quick_move", target: cleanTarget },
    {
      successMessage: `Quick Move → ${label}`,
      refreshDelayMs: 320,
    }
  );
}

function sendStepJog(dx, dy, dz) {
  if (!ctrlCanJog(state.lastStatus)) {
    const st = state.lastStatus?.machine?.state || "Offline";
    showControlToast(`Jog locked while machine is ${st}.`, "error");
    return;
  }
  const feed = dz !== 0 ? 500 : state.ctrlStepMm >= 10 ? 1500 : state.ctrlStepMm >= 1 ? 900 : 300;
  const payload = { action: "jog", feed };
  const parts = [];
  if (dx !== 0) {
    payload.dx = Number(dx.toFixed(3));
    parts.push(`X ${dx > 0 ? "+" : ""}${formatStepText(Math.abs(dx))}`);
  }
  if (dy !== 0) {
    payload.dy = Number(dy.toFixed(3));
    parts.push(`Y ${dy > 0 ? "+" : ""}${formatStepText(Math.abs(dy))}`);
  }
  if (dz !== 0) {
    payload.dz = Number(dz.toFixed(3));
    parts.push(`Z ${dz > 0 ? "+" : ""}${formatStepText(Math.abs(dz))}`);
  }
  postMachineAction(payload, {
    successMessage: `Jog ${parts.join(" ")}`,
    refreshDelayMs: 260,
  });
}

function computeXyJoystickVector(clientX, clientY, padEl) {
  const rect = padEl.getBoundingClientRect();
  const cx = rect.left + rect.width / 2;
  const cy = rect.top + rect.height / 2;
  const maxR = Math.max(24, Math.min(rect.width, rect.height) * 0.44);
  let dxPx = clientX - cx;
  let dyPx = clientY - cy;
  let dist = Math.hypot(dxPx, dyPx);
  if (dist > maxR) {
    const scale = maxR / dist;
    dxPx *= scale;
    dyPx *= scale;
    dist = maxR;
  }
  const norm = dist / maxR;
  if (norm < 0.16) {
    return { active: false, dxPx, dyPx, zone: "", dx: 0, dy: 0, feed: 0, label: "XY Drag" };
  }
  let nx = dxPx / dist;
  let ny = dyPx / dist; // Screen down = +Y (front), screen up = -Y (back)
  // ±18 degree cardinal axis snapping
  const sinSnap = Math.sin((18 * Math.PI) / 180);
  if (Math.abs(nx) < sinSnap) {
    nx = 0;
    ny = ny >= 0 ? 1 : -1;
  } else if (Math.abs(ny) < sinSnap) {
    ny = 0;
    nx = nx >= 0 ? 1 : -1;
  }

  let zone = "slow";
  let zoneLabel = "SLOW";
  let step = 0.25;
  let feed = 150;
  if (norm >= 0.7) {
    zone = "fast";
    zoneLabel = "FAST";
    step = 4.0;
    feed = 1500;
  } else if (norm >= 0.4) {
    zone = "med";
    zoneLabel = "MED";
    step = 1.5;
    feed = 600;
  }

  const dx = Number((nx * step).toFixed(3));
  const dy = Number((ny * step).toFixed(3));
  const dirs = [];
  if (dx > 0.01) dirs.push("+X");
  else if (dx < -0.01) dirs.push("−X");
  if (dy > 0.01) dirs.push("+Y");
  else if (dy < -0.01) dirs.push("−Y");

  return {
    active: true,
    dxPx,
    dyPx,
    zone,
    dx,
    dy,
    feed,
    label: `${zoneLabel} · ${dirs.join(" ")}`,
  };
}

function updateXyPuckVisual(vec) {
  const puck = queryRole("ctrl-xy-puck");
  const readout = queryRole("ctrl-xy-readout");
  if (puck) {
    const x = vec ? vec.dxPx : 0;
    const y = vec ? vec.dyPx : 0;
    puck.style.transform = `translate(calc(-50% + ${x.toFixed(1)}px), calc(-50% + ${y.toFixed(1)}px))`;
    puck.classList?.toggle?.("zone-slow", vec?.zone === "slow");
    puck.classList?.toggle?.("zone-med", vec?.zone === "med");
    puck.classList?.toggle?.("zone-fast", vec?.zone === "fast");
  }
  if (readout) {
    readout.textContent = vec?.label || "XY Drag";
  }
}

async function fireXyPulseOnce() {
  const vec = state.ctrlXyVec;
  if (!vec || !vec.active || state.ctrlJogInFlight) return;
  if (!ctrlCanJog(state.lastStatus)) {
    stopXyJoystick(false);
    const st = state.lastStatus?.machine?.state || "Offline";
    showControlToast(`Jog locked while machine is ${st}.`, "error");
    return;
  }
  state.ctrlJogInFlight = true;
  const payload = { action: "jog", feed: vec.feed };
  if (Math.abs(vec.dx) > 0.001) payload.dx = vec.dx;
  if (Math.abs(vec.dy) > 0.001) payload.dy = vec.dy;
  try {
    await postMachineAction(payload, { refresh: false });
  } finally {
    state.ctrlJogInFlight = false;
  }
}

function stopXyJoystick(refreshAfter = true) {
  state.ctrlXyPointerId = null;
  state.ctrlXyVec = null;
  if (state.ctrlXyTimerId !== null) {
    clearInterval(state.ctrlXyTimerId);
    state.ctrlXyTimerId = null;
  }
  updateXyPuckVisual(null);
  if (refreshAfter) {
    scheduleControlFastPoll(260);
  }
}

function computeZLeverVector(clientY, leverEl) {
  const rect = leverEl.getBoundingClientRect();
  const cy = rect.top + rect.height / 2;
  const maxD = Math.max(24, rect.height * 0.42);
  let dyPx = clientY - cy;
  if (dyPx > maxD) dyPx = maxD;
  if (dyPx < -maxD) dyPx = -maxD;
  const norm = Math.abs(dyPx) / maxD;
  if (norm < 0.16) {
    return { active: false, dyPx, zone: "", dz: 0, feed: 0, label: "Z" };
  }
  const dir = dyPx < 0 ? 1 : -1; // UP = +Z, DOWN = -Z
  let zone = "slow";
  let step = 0.15;
  let feed = 100;
  if (norm >= 0.7) {
    zone = "fast";
    step = 2.5;
    feed = 800;
  } else if (norm >= 0.4) {
    zone = "med";
    step = 0.75;
    feed = 350;
  }
  const dz = Number((dir * step).toFixed(3));
  return {
    active: true,
    dyPx,
    zone,
    dz,
    feed,
    label: dir > 0 ? "+Z" : "−Z",
  };
}

function updateZHandleVisual(vec) {
  const handle = queryRole("ctrl-z-handle");
  if (!handle) return;
  const y = vec ? vec.dyPx : 0;
  handle.style.transform = `translate(-50%, calc(-50% + ${y.toFixed(1)}px))`;
  handle.textContent = vec?.label || "Z";
  handle.classList?.toggle?.("zone-slow", vec?.zone === "slow");
  handle.classList?.toggle?.("zone-med", vec?.zone === "med");
  handle.classList?.toggle?.("zone-fast", vec?.zone === "fast");
}

async function fireZPulseOnce() {
  const vec = state.ctrlZVec;
  if (!vec || !vec.active || state.ctrlJogInFlight) return;
  if (!ctrlCanJog(state.lastStatus)) {
    stopZLever(false);
    const st = state.lastStatus?.machine?.state || "Offline";
    showControlToast(`Jog locked while machine is ${st}.`, "error");
    return;
  }
  state.ctrlJogInFlight = true;
  try {
    await postMachineAction({ action: "jog", dz: vec.dz, feed: vec.feed }, { refresh: false });
  } finally {
    state.ctrlJogInFlight = false;
  }
}

function stopZLever(refreshAfter = true) {
  state.ctrlZPointerId = null;
  state.ctrlZVec = null;
  if (state.ctrlZTimerId !== null) {
    clearInterval(state.ctrlZTimerId);
    state.ctrlZTimerId = null;
  }
  updateZHandleVisual(null);
  if (refreshAfter) {
    scheduleControlFastPoll(260);
  }
}

function renderLightButtons(status) {
  const conn = status?.connection || {};
  const mach = status?.machine || {};
  const isConnected = Boolean(conn.connected || conn.mode === "demo");
  const lightOn = typeof mach.light_on === "boolean" ? mach.light_on : null;
  const label = lightOn === true ? "💡 Light: ON" : lightOn === false ? "💡 Light: OFF" : "💡 Light";
  const pressed = lightOn === true ? "true" : lightOn === false ? "false" : "mixed";

  for (const role of ["ctrl-btn-light", "cam-btn-light"]) {
    const btn = queryRole(role);
    if (!btn) continue;
    btn.disabled = !isConnected || state.ctrlLightBusy;
    btn.textContent = label;
    btn.classList?.toggle?.("btn-toggle-active", isConnected && lightOn === true);
    btn.setAttribute?.("aria-pressed", pressed);
  }
}

async function toggleMachineLightAction() {
  if (state.ctrlLightBusy) return;
  const conn = state.lastStatus?.connection || {};
  const isConnected = Boolean(conn.connected || conn.mode === "demo");
  if (!isConnected) return;

  const curLight = state.lastStatus?.machine?.light_on;
  const action = curLight === true ? "light_off" : curLight === false ? "light_on" : "light_toggle";
  state.ctrlLightBusy = true;
  renderLightButtons(state.lastStatus);
  try {
    const res = await postMachineAction(
      { action },
      {
        successMessage:
          action === "light_off"
            ? "Enclosure light turned OFF"
            : action === "light_on"
              ? "Enclosure light turned ON"
              : "Toggled enclosure light",
      }
    );
    if (res?.ok && typeof res.data?.light_on === "boolean" && state.lastStatus?.machine) {
      state.lastStatus.machine.light_on = res.data.light_on;
    }
  } finally {
    state.ctrlLightBusy = false;
    renderLightButtons(state.lastStatus);
  }
}

function renderControlPanel(status) {
  const body = queryRole("ctrl-body");
  const btnCollapse = queryRole("ctrl-btn-collapse");
  const tabJob = queryRole("ctrl-tab-job");
  const tabJog = queryRole("ctrl-tab-jog");
  const jobPanel = queryRole("ctrl-job-panel");
  const jogPanel = queryRole("ctrl-jog-panel");

  if (body) body.hidden = state.ctrlCollapsed;
  if (btnCollapse) {
    btnCollapse.textContent = state.ctrlCollapsed ? "▸ Show" : "▾ Hide";
    btnCollapse.setAttribute?.("aria-expanded", state.ctrlCollapsed ? "false" : "true");
  }

  const isJogMode = state.ctrlMode === "jog";
  if (tabJob) {
    tabJob.classList?.toggle?.("active", !isJogMode);
    tabJob.setAttribute?.("aria-selected", !isJogMode ? "true" : "false");
  }
  if (tabJog) {
    tabJog.classList?.toggle?.("active", isJogMode);
    tabJog.setAttribute?.("aria-selected", isJogMode ? "true" : "false");
  }
  if (jobPanel) jobPanel.hidden = isJogMode;
  if (jogPanel) jogPanel.hidden = !isJogMode;

  const conn = status?.connection || {};
  const mach = status?.machine || {};
  const ntc = status?.next_tool_change || {};
  const isDemo = conn.mode === "demo";
  const isConnected = Boolean(conn.connected || isDemo);
  const machState = String(mach.state || (isConnected ? "Idle" : "Offline"));
  const stLow = machState.toLowerCase();
  const canJog = ctrlCanJog(status);
  const isAlarm = isConnected && stLow === "alarm";
  const isWaitingTool = isConnected && (stLow === "tool" || Boolean(ntc.waiting_now));
  const isPaused = isConnected && ctrlIsPausedState(machState, isWaitingTool);

  renderLightButtons(status);

  const btnHeroConfirm = queryRole("hero-btn-confirm-tool");
  if (btnHeroConfirm) {
    btnHeroConfirm.hidden = !(isConnected && !isDemo && isWaitingTool);
  }
  const sp = status?.scheduled_pause || {};
  const btnHeroResumePaused = queryRole("hero-btn-resume-paused");
  if (btnHeroResumePaused) {
    btnHeroResumePaused.hidden = !(isConnected && !isWaitingTool && Boolean(sp.triggered_now));
  }
  const btnCtrlConfirm = queryRole("ctrl-btn-confirm-tool");
  if (btnCtrlConfirm) {
    btnCtrlConfirm.hidden = !isWaitingTool;
    btnCtrlConfirm.disabled = !isWaitingTool;
  }

  // Status pill
  const pill = queryRole("ctrl-status-pill");
  if (pill) {
    pill.className = "ctrl-status-pill";
    if (!isConnected) {
      pill.classList.add("ctrl-status-off");
      pill.textContent = "Disconnected";
    } else if (isAlarm) {
      pill.classList.add("ctrl-status-alarm");
      pill.textContent = "Alarm · Unlock Needed";
    } else if (isJogMode) {
      if (canJog) {
        pill.classList.add(isPaused ? "ctrl-status-warn" : "ctrl-status-ready");
        pill.textContent =
          stLow === "run" || stLow === "jog"
            ? "Moving…"
            : isPaused
            ? "Jog Ready (Paused)"
            : "Jog Ready";
      } else {
        pill.classList.add("ctrl-status-locked");
        pill.textContent = `Jog Locked (${machState})`;
      }
    } else if (stLow === "run") {
      pill.classList.add("ctrl-status-ready");
      pill.textContent = "Cutting";
    } else if (isPaused) {
      pill.classList.add("ctrl-status-warn");
      pill.textContent = stLow === "tool" ? "Paused · Tool Swap" : `Paused (${machState})`;
    } else {
      pill.classList.add("ctrl-status-idle");
      pill.textContent = machState;
    }
  }

  // RGB DRO & live feed/RPM
  const wpos = Array.isArray(mach.wpos) ? mach.wpos : [0, 0, 0];
  const fmtCoord = (v) => {
    const n = Number(v || 0);
    return `${n >= 0 ? "+" : ""}${n.toFixed(2)}`;
  };
  const dxVal = queryRole("ctrl-dro-x-val");
  const dyVal = queryRole("ctrl-dro-y-val");
  const dzVal = queryRole("ctrl-dro-z-val");
  if (dxVal) dxVal.textContent = fmtCoord(wpos[0]);
  if (dyVal) dyVal.textContent = fmtCoord(wpos[1]);
  if (dzVal) dzVal.textContent = fmtCoord(wpos[2]);

  const liveFeed = queryRole("ctrl-live-feed");
  const liveRpm = queryRole("ctrl-live-rpm");
  if (liveFeed) liveFeed.textContent = `${Math.round(Number(mach.feed_cur || 0))} mm/min`;
  if (liveRpm) liveRpm.textContent = `${Math.round(Number(mach.rpm || 0))} RPM`;

  // Hold / Resume button
  const btnHold = queryRole("ctrl-btn-hold-resume");
  const lblHold = queryRole("ctrl-hold-label");
  const subHold = queryRole("ctrl-hold-sub");
  if (btnHold) {
    btnHold.disabled = !isConnected;
    btnHold.classList?.toggle?.("is-resume", isPaused);
  }
  if (lblHold) lblHold.textContent = isPaused ? "▶ RESUME" : "⏸ HOLD";
  if (subHold) subHold.textContent = isPaused ? "Continue Cut" : "Pause Feed";

  const btnPauseAfter = queryRole("ctrl-btn-pause-after-op");
  const lblPauseAfter = queryRole("ctrl-pause-after-label");
  const subPauseAfter = queryRole("ctrl-pause-after-sub");
  const spCurArmed = Boolean(sp.current_op_armed);
  const spCurElig = Boolean(sp.current_op_eligible);
  if (btnPauseAfter) {
    btnPauseAfter.disabled = !spCurElig && !spCurArmed;
    btnPauseAfter.classList?.toggle?.("is-armed", spCurArmed);
    btnPauseAfter.setAttribute?.("aria-pressed", spCurArmed ? "true" : "false");
  }
  if (lblPauseAfter) lblPauseAfter.textContent = spCurArmed ? "⏸ PAUSE ARMED" : "⏸ PAUSE AFTER OP";
  if (subPauseAfter) {
    subPauseAfter.textContent = spCurArmed
      ? "Tap to Cancel Auto-Hold"
      : spCurElig
        ? "Auto-Hold at Op End"
        : "Unavailable for Op";
  }

  const btnAbort = queryRole("ctrl-btn-abort");
  if (btnAbort) btnAbort.disabled = !isConnected;

  // Unlock buttons (amber highlight when in Alarm)
  const btnUnlockJob = queryRole("ctrl-btn-unlock-job");
  const btnUnlockJog = queryRole("ctrl-btn-unlock-jog");
  if (btnUnlockJob) {
    btnUnlockJob.disabled = !isConnected;
    btnUnlockJob.classList?.toggle?.("is-alarm", isAlarm);
  }
  if (btnUnlockJog) {
    btnUnlockJog.disabled = !isConnected;
    btnUnlockJog.classList?.toggle?.("is-alarm", isAlarm);
  }

  // Overrides
  const feedOv = Math.round(Number(mach.feed_override_pct || 100));
  const spindleOv = Math.round(Number(mach.spindle_override_pct || 100));
  const feedOvEl = queryRole("ctrl-feed-ov-val");
  const spindleOvEl = queryRole("ctrl-spindle-ov-val");
  if (feedOvEl) feedOvEl.textContent = `${feedOv}%`;
  if (spindleOvEl) spindleOvEl.textContent = `${spindleOv}%`;

  for (const r of [
    "ctrl-feed-down",
    "ctrl-feed-reset",
    "ctrl-feed-up",
    "ctrl-spindle-down",
    "ctrl-spindle-reset",
    "ctrl-spindle-up",
  ]) {
    const b = queryRole(r);
    if (b) b.disabled = !isConnected;
  }

  // Jog controls disabled state
  for (const r of [
    "ctrl-step-ym",
    "ctrl-step-yp",
    "ctrl-step-xm",
    "ctrl-step-xp",
    "ctrl-step-zp",
    "ctrl-step-zm",
    "ctrl-goto-go",
    "ctrl-btn-open-quick-move",
  ]) {
    const b = queryRole(r);
    if (b) b.disabled = !canJog;
  }
  const qmSub = queryRole("ctrl-quick-move-sub");
  if (qmSub) {
    if (canJog) {
      qmSub.hidden = true;
      qmSub.textContent = "";
    } else {
      const rpm = Number(mach.rpm || 0);
      const reason = !isConnected
        ? "Offline"
        : isAlarm
        ? "Unlock first"
        : rpm >= 10
        ? "Spindle on"
        : "Idle / Hold only";
      qmSub.textContent = reason;
      qmSub.hidden = false;
    }
  }
  const qmDrawer = queryRole("ctrl-quick-move-drawer");
  qmDrawer?.querySelectorAll?.("[data-quick-move]")?.forEach((btn) => {
    btn.disabled = !canJog;
  });
  if (!canJog && state.ctrlQuickMoveOpen) {
    state.ctrlQuickMoveOpen = false;
  }
  const xyPad = queryRole("ctrl-xy-pad");
  const zLever = queryRole("ctrl-z-lever");
  if (xyPad) xyPad.classList?.toggle?.("is-disabled", !canJog);
  if (zLever) zLever.classList?.toggle?.("is-disabled", !canJog);

  syncAbortButtonUi();
  syncJogStepLabels();
  syncGotoDrawerUi();
  syncQuickMoveDrawerUi();
}

function initControlPanel() {
  try {
    state.ctrlCollapsed = localStorage.getItem("z1_monitor_ctrl_collapsed") === "1";
    state.ctrlAbortHoldMode = localStorage.getItem("z1_monitor_abort_hold") === "1";
  } catch (_) {}

  const btnCollapse = queryRole("ctrl-btn-collapse");
  const tabJob = queryRole("ctrl-tab-job");
  const tabJog = queryRole("ctrl-tab-jog");
  const btnToJog = queryRole("ctrl-btn-to-jog");
  const btnToJob = queryRole("ctrl-btn-to-job");

  const setCtrlMode = (mode) => {
    state.ctrlMode = mode === "jog" ? "jog" : "job";
    if (state.ctrlMode === "job") {
      stopXyJoystick(false);
      stopZLever(false);
      state.ctrlGotoOpen = false;
    } else {
      state.ctrlQuickMoveOpen = false;
      clearAbortArmState();
    }
    renderControlPanel(state.lastStatus);
  };

  if (btnCollapse) {
    btnCollapse.addEventListener("click", () => {
      state.ctrlCollapsed = !state.ctrlCollapsed;
      if (state.ctrlCollapsed) {
        stopXyJoystick(false);
        stopZLever(false);
        clearAbortArmState();
      }
      try {
        localStorage.setItem("z1_monitor_ctrl_collapsed", state.ctrlCollapsed ? "1" : "0");
      } catch (_) {}
      renderControlPanel(state.lastStatus);
    });
  }

  tabJob?.addEventListener("click", () => setCtrlMode("job"));
  tabJog?.addEventListener("click", () => setCtrlMode("jog"));
  btnToJog?.addEventListener("click", () => setCtrlMode("jog"));
  btnToJob?.addEventListener("click", () => setCtrlMode("job"));
  queryRole("ctrl-btn-light")?.addEventListener("click", () => toggleMachineLightAction());

  // DRO clicks -> open Goto / Move-By for that axis
  queryRole("ctrl-dro-x")?.addEventListener("click", () => openGotoForAxis("X"));
  queryRole("ctrl-dro-y")?.addEventListener("click", () => openGotoForAxis("Y"));
  queryRole("ctrl-dro-z")?.addEventListener("click", () => openGotoForAxis("Z"));

  // Hold / Resume & Confirm Tool Change
  queryRole("hero-btn-confirm-tool")?.addEventListener("click", () => {
    confirmToolChangeAction();
  });
  queryRole("hero-btn-resume-paused")?.addEventListener("click", () => {
    postMachineAction({ action: "resume" }, { successMessage: "Resume sent to CNC" });
  });
  queryRole("ctrl-btn-confirm-tool")?.addEventListener("click", () => {
    confirmToolChangeAction();
  });

  queryRole("ctrl-btn-pause-after-op")?.addEventListener("click", () => {
    postScheduledPause({ action: "toggle_current" });
  });

  if (els.segmentsList) {
    els.segmentsList.addEventListener("click", (ev) => {
      const btn = ev.target?.closest?.('[data-action="toggle-pause-after"]');
      if (!btn) return;
      const segIdx = Number.parseInt(btn.getAttribute("data-seg-idx") || "", 10);
      if (Number.isInteger(segIdx) && segIdx >= 0) {
        postScheduledPause({ segment_index: segIdx });
      }
    });
  }

  queryRole("ctrl-btn-hold-resume")?.addEventListener("click", () => {
    const machState = state.lastStatus?.machine?.state || "";
    const waitingTool = Boolean(state.lastStatus?.next_tool_change?.waiting_now);
    const isPaused = ctrlIsPausedState(machState, waitingTool);
    const action = isPaused ? "resume" : "suspend";
    postMachineAction(
      { action },
      { successMessage: isPaused ? "Resume sent to CNC" : "Feed hold sent to CNC" }
    );
  });

  // Unlock (both modes)
  const triggerUnlock = () => {
    postMachineAction({ action: "unlock" }, { successMessage: "Unlock sent (alarm cleared)" });
  };
  queryRole("ctrl-btn-unlock-job")?.addEventListener("click", triggerUnlock);
  queryRole("ctrl-btn-unlock-jog")?.addEventListener("click", triggerUnlock);

  // Abort guard mode toggle
  queryRole("ctrl-btn-abort-mode")?.addEventListener("click", () => {
    clearAbortArmState();
    state.ctrlAbortHoldMode = !state.ctrlAbortHoldMode;
    try {
      localStorage.setItem("z1_monitor_abort_hold", state.ctrlAbortHoldMode ? "1" : "0");
    } catch (_) {}
    syncAbortButtonUi();
  });

  // Abort button (supports both 2x Tap and Hold 1.5s safety modes)
  const btnAbort = queryRole("ctrl-btn-abort");
  if (btnAbort) {
    btnAbort.addEventListener("click", () => {
      if (state.ctrlAbortHoldMode) return;
      const now = performance.now();
      if (state.ctrlAbortArmedUntilMs > now) {
        clearAbortArmState();
        syncAbortButtonUi();
        postMachineAction({ action: "abort" }, { successMessage: "Abort sent to CNC" });
      } else {
        clearAbortArmState();
        state.ctrlAbortArmedUntilMs = now + 3000;
        syncAbortButtonUi();
        state.ctrlAbortArmTimerId = setTimeout(() => {
          clearAbortArmState();
          syncAbortButtonUi();
        }, 3050);
      }
    });

    const cancelHoldAbort = () => {
      if (!state.ctrlAbortHoldStartMs) return;
      clearAbortArmState();
      syncAbortButtonUi();
    };

    btnAbort.addEventListener("pointerdown", (e) => {
      if (!state.ctrlAbortHoldMode || btnAbort.disabled) return;
      clearAbortArmState();
      state.ctrlAbortHoldStartMs = performance.now();
      btnAbort.setPointerCapture?.(e.pointerId);
      syncAbortButtonUi();
      const stepHold = () => {
        if (!state.ctrlAbortHoldStartMs) return;
        const pct = Math.min(1, (performance.now() - state.ctrlAbortHoldStartMs) / 1500);
        const fillEl = queryRole("ctrl-abort-fill");
        if (fillEl) fillEl.style.width = `${(pct * 100).toFixed(1)}%`;
        if (pct >= 1) {
          clearAbortArmState();
          syncAbortButtonUi();
          postMachineAction({ action: "abort" }, { successMessage: "Abort sent to CNC" });
          return;
        }
        state.ctrlAbortHoldRafId = requestAnimationFrame(stepHold);
      };
      state.ctrlAbortHoldRafId = requestAnimationFrame(stepHold);
    });
    btnAbort.addEventListener("pointerup", cancelHoldAbort);
    btnAbort.addEventListener("pointercancel", cancelHoldAbort);
    btnAbort.addEventListener("pointerleave", cancelHoldAbort);
  }

  // Feed & Spindle Overrides
  const ovMap = [
    ["ctrl-feed-down", "feed_down", "Feed override −10%"],
    ["ctrl-feed-reset", "feed_reset", "Feed override reset to 100%"],
    ["ctrl-feed-up", "feed_up", "Feed override +10%"],
    ["ctrl-spindle-down", "spindle_down", "Spindle speed override −10%"],
    ["ctrl-spindle-reset", "spindle_reset", "Spindle speed override reset to 100%"],
    ["ctrl-spindle-up", "spindle_up", "Spindle speed override +10%"],
  ];
  for (const [role, action, msg] of ovMap) {
    queryRole(role)?.addEventListener("click", () => {
      postMachineAction({ action }, { successMessage: msg, refreshDelayMs: 250 });
    });
  }

  // Step size selector
  const card = queryRole("ctrl-card");
  card?.querySelectorAll?.("[data-jog-step]")?.forEach((btn) => {
    btn.addEventListener("click", () => {
      const val = Number(btn.getAttribute("data-jog-step"));
      if (Number.isFinite(val) && val > 0) {
        state.ctrlStepMm = val;
        syncJogStepLabels();
      }
    });
  });

  // Step directional buttons (-Y is TOP / back, +Y is BOTTOM / front)
  queryRole("ctrl-step-ym")?.addEventListener("click", () => sendStepJog(0, -state.ctrlStepMm, 0));
  queryRole("ctrl-step-yp")?.addEventListener("click", () => sendStepJog(0, state.ctrlStepMm, 0));
  queryRole("ctrl-step-xm")?.addEventListener("click", () => sendStepJog(-state.ctrlStepMm, 0, 0));
  queryRole("ctrl-step-xp")?.addEventListener("click", () => sendStepJog(state.ctrlStepMm, 0, 0));
  queryRole("ctrl-step-zp")?.addEventListener("click", () => sendStepJog(0, 0, state.ctrlStepMm));
  queryRole("ctrl-step-zm")?.addEventListener("click", () => sendStepJog(0, 0, -state.ctrlStepMm));

  // Quick Move preset drawer controls (2-tap safety: open -> tap preset -> auto-close)
  queryRole("ctrl-btn-open-quick-move")?.addEventListener("click", () => {
    if (!ctrlCanJog(state.lastStatus)) {
      const st = state.lastStatus?.machine?.state || "Offline";
      showControlToast(`Quick Move locked while machine is ${st}.`, "error");
      return;
    }
    state.ctrlQuickMoveOpen = !state.ctrlQuickMoveOpen;
    if (state.ctrlQuickMoveOpen) {
      state.ctrlGotoOpen = false;
      syncGotoDrawerUi();
    }
    syncQuickMoveDrawerUi();
  });
  queryRole("ctrl-quick-move-close")?.addEventListener("click", () => {
    state.ctrlQuickMoveOpen = false;
    syncQuickMoveDrawerUi();
  });
  const quickMoveDrawer = queryRole("ctrl-quick-move-drawer");
  quickMoveDrawer?.querySelectorAll?.("[data-quick-move]")?.forEach((btn) => {
    btn.addEventListener("click", () => {
      submitQuickMove(btn.getAttribute("data-quick-move"));
    });
  });

  // Goto / Move-By drawer controls
  queryRole("ctrl-btn-open-goto")?.addEventListener("click", () => {
    if (state.ctrlGotoOpen) {
      state.ctrlGotoOpen = false;
      syncGotoDrawerUi();
    } else {
      openGotoForAxis(state.ctrlGotoAxis);
    }
  });
  queryRole("ctrl-goto-close")?.addEventListener("click", () => {
    state.ctrlGotoOpen = false;
    syncGotoDrawerUi();
  });
  queryRole("ctrl-goto-zero")?.addEventListener("click", () => {
    const inp = queryRole("ctrl-goto-input");
    if (inp) {
      inp.value = "0.0";
      inp.focus?.();
    }
  });
  queryRole("ctrl-goto-go")?.addEventListener("click", () => submitGotoMove());
  queryRole("ctrl-goto-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitGotoMove();
    } else if (e.key === "Escape") {
      state.ctrlGotoOpen = false;
      syncGotoDrawerUi();
    }
  });
  const gotoDrawer = queryRole("ctrl-goto-drawer");
  gotoDrawer?.querySelectorAll?.("[data-goto-axis]")?.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.ctrlGotoAxis = btn.getAttribute("data-goto-axis") || "X";
      syncGotoDrawerUi();
      if (state.ctrlGotoMode === "abs") {
        const wpos = Array.isArray(state.lastStatus?.machine?.wpos)
          ? state.lastStatus.machine.wpos
          : [0, 0, 0];
        const idx = state.ctrlGotoAxis === "X" ? 0 : state.ctrlGotoAxis === "Y" ? 1 : 2;
        const inp = queryRole("ctrl-goto-input");
        if (inp) inp.value = Number(wpos[idx] || 0).toFixed(2);
      }
    });
  });
  gotoDrawer?.querySelectorAll?.("[data-goto-mode]")?.forEach((btn) => {
    btn.addEventListener("click", () => {
      state.ctrlGotoMode = btn.getAttribute("data-goto-mode") === "rel" ? "rel" : "abs";
      syncGotoDrawerUi();
      const inp = queryRole("ctrl-goto-input");
      if (inp && state.ctrlGotoMode === "rel") {
        inp.value = "";
        inp.focus?.();
      }
    });
  });

  // 3-Zone XY Joystick (Pointer Events)
  const xyPad = queryRole("ctrl-xy-pad");
  if (xyPad) {
    xyPad.addEventListener("pointerdown", (e) => {
      if (!ctrlCanJog(state.lastStatus)) {
        const st = state.lastStatus?.machine?.state || "Offline";
        showControlToast(`Jog locked while machine is ${st}.`, "error");
        return;
      }
      e.preventDefault();
      state.ctrlXyPointerId = e.pointerId;
      xyPad.setPointerCapture?.(e.pointerId);
      state.ctrlXyVec = computeXyJoystickVector(e.clientX, e.clientY, xyPad);
      updateXyPuckVisual(state.ctrlXyVec);
      if (state.ctrlXyVec.active) {
        fireXyPulseOnce();
      }
      if (state.ctrlXyTimerId !== null) clearInterval(state.ctrlXyTimerId);
      state.ctrlXyTimerId = setInterval(() => {
        fireXyPulseOnce();
      }, 180);
    });
    xyPad.addEventListener("pointermove", (e) => {
      if (state.ctrlXyPointerId !== e.pointerId) return;
      e.preventDefault();
      state.ctrlXyVec = computeXyJoystickVector(e.clientX, e.clientY, xyPad);
      updateXyPuckVisual(state.ctrlXyVec);
    });
    const endXy = (e) => {
      if (state.ctrlXyPointerId !== e.pointerId) return;
      stopXyJoystick(true);
    };
    xyPad.addEventListener("pointerup", endXy);
    xyPad.addEventListener("pointercancel", endXy);
  }

  // 3-Zone Vertical Z Lever (Pointer Events)
  const zLever = queryRole("ctrl-z-lever");
  if (zLever) {
    zLever.addEventListener("pointerdown", (e) => {
      if (!ctrlCanJog(state.lastStatus)) {
        const st = state.lastStatus?.machine?.state || "Offline";
        showControlToast(`Jog locked while machine is ${st}.`, "error");
        return;
      }
      e.preventDefault();
      state.ctrlZPointerId = e.pointerId;
      zLever.setPointerCapture?.(e.pointerId);
      state.ctrlZVec = computeZLeverVector(e.clientY, zLever);
      updateZHandleVisual(state.ctrlZVec);
      if (state.ctrlZVec.active) {
        fireZPulseOnce();
      }
      if (state.ctrlZTimerId !== null) clearInterval(state.ctrlZTimerId);
      state.ctrlZTimerId = setInterval(() => {
        fireZPulseOnce();
      }, 180);
    });
    zLever.addEventListener("pointermove", (e) => {
      if (state.ctrlZPointerId !== e.pointerId) return;
      e.preventDefault();
      state.ctrlZVec = computeZLeverVector(e.clientY, zLever);
      updateZHandleVisual(state.ctrlZVec);
    });
    const endZ = (e) => {
      if (state.ctrlZPointerId !== e.pointerId) return;
      stopZLever(true);
    };
    zLever.addEventListener("pointerup", endZ);
    zLever.addEventListener("pointercancel", endZ);
  }

  renderControlPanel(state.lastStatus);
}

// ----------------------------------------------------------------------------
// Client-Side Standalone Mode, USB WebSerial, Local Server URL & Direct Upload
// ----------------------------------------------------------------------------
function syncStandaloneUi() {
  const isStandalone = Boolean(state.standaloneMode);
  const usbConnected = Boolean(state.standaloneBackend?.usb?.connected);
  const hasWebSerial = Boolean(
    typeof globalThis !== "undefined" && globalThis.Z1Standalone?.Z1WebSerialClient?.isSupported?.()
  );

  const badge = queryRole("standalone-mode-badge");
  const hint = queryRole("standalone-conn-hint");
  const btnUsbConn = queryRole("btn-usb-connect");
  const btnUsbDisc = queryRole("btn-usb-disconnect");
  const localBinBox = queryRole("xteink-local-bin-box");
  const localBinHint = queryRole("xteink-local-bin-hint");

  if (badge) {
    badge.className = "standalone-mode-badge";
    if (usbConnected) {
      badge.classList.add("is-usb");
      badge.textContent = "USB WebSerial Live";
    } else if (isStandalone) {
      badge.classList.add("is-standalone");
      badge.textContent = "Standalone Browser Mode";
    } else if (state.customServerUrl) {
      badge.textContent = `Server (${state.customServerUrl})`;
    } else {
      badge.textContent = "Local Server Mode";
    }
  }

  if (hint) {
    if (usbConnected) {
      hint.textContent = `Direct USB connection (${state.standaloneBackend.usb.portLabel || "Serial"}) — full control, jog & SD upload active`;
    } else if (isStandalone) {
      hint.textContent = "Running 100% client-side. Connect Z1 via USB, drop a .NC file, start Demo, or set a Local Server URL.";
    } else {
      hint.textContent = "Connected to local z1-monitor server (Wi-Fi TCP :2222, UDP :3333 & companions enabled)";
    }
  }

  if (btnUsbConn) {
    btnUsbConn.hidden = usbConnected;
    btnUsbConn.disabled = !hasWebSerial;
    btnUsbConn.title = hasWebSerial
      ? "Connect directly to a Makera Z1 over USB using WebSerial (no Python server required)"
      : "WebSerial USB requires Desktop Chrome, Edge, or Brave over HTTPS/localhost";
  }
  if (btnUsbDisc) {
    btnUsbDisc.hidden = !usbConnected;
  }

  // Keep server-only panels visible with explicit disabled tooltips in Standalone Mode
  if (els.btnConnect) {
    if (isStandalone) {
      els.btnConnect.disabled = true;
      els.btnConnect.title =
        "Wi-Fi TCP :2222 requires the local z1-monitor Python server (browsers cannot open raw TCP sockets). Use USB WebSerial or Server URL below.";
    } else {
      els.btnConnect.disabled = false;
      els.btnConnect.title = "Connect to Makera Z1 over LAN Wi-Fi TCP :2222";
    }
  }
  if (els.discoveredSelect) {
    els.discoveredSelect.disabled = isStandalone;
    els.discoveredSelect.title = isStandalone
      ? "UDP :3333 LAN auto-discovery requires the local z1-monitor Python server."
      : "Discovered Makera Z1 machines on LAN";
  }
  const camToggle = queryRole("cam-btn-toggle");
  if (camToggle) {
    if (isStandalone) {
      camToggle.disabled = true;
      camToggle.title = "Enclosure camera proxy (:82) requires the local z1-monitor Python server.";
    } else {
      camToggle.disabled = false;
      camToggle.title = "Show or hide enclosure camera stream";
    }
  }
  if (localBinBox) {
    const boardKey = state.xteinkSelectedBoard || "x4pro";
    const srvBoard = (state.xteinkFirmwareInfo?.boards || []).find((b) => b.board === boardKey);
    const showPicker = isStandalone || Boolean(srvBoard && srvBoard.available === false);
    localBinBox.hidden = !showPicker;
    if (localBinHint && showPicker) {
      const relUrl = state.standaloneManifest?.releases_url || "";
      localBinHint.innerHTML = relUrl
        ? `Download the matching <code>.bin</code> from <a href="${escapeHtml(relUrl)}" target="_blank" rel="noopener">GitHub Releases</a> and select it here to flash over USB (zero server required).`
        : "Download the matching <code>.bin</code> from GitHub Releases and select it here to flash over USB (zero server required).";
    }
  }
  const uploadTarget = queryRole("z1-upload-target");
  if (uploadTarget) {
    const loadedName = state.lastStatus?.job?.loaded ? state.lastStatus.job.filename : "";
    uploadTarget.textContent = loadedName
      ? `Default: ${baseFilename(loadedName)} (or choose another .nc file below)`
      : "Choose a .nc file below (or load one in the monitor first)";
  }
}

function setZ1UploadStatus(msg, tone = "") {
  const el = queryRole("z1-upload-status");
  if (!el) return;
  el.textContent = String(msg || "");
  el.className = "z1-upload-status";
  if (tone === "ok") el.classList.add("is-ok");
  if (tone === "error") el.classList.add("is-error");
  el.hidden = !msg;
}

async function submitZ1DirectJob(startJob) {
  if (state.z1UploadBusy) return;
  const fileInp = queryRole("z1-upload-file-input");
  const pickedFile = fileInp?.files?.[0] || null;
  const loadedJob = state.lastStatus?.job;
  const autoBlow = Boolean(queryRole("z1-upload-auto-blow")?.checked ?? true);
  const blowPwrRaw = String(queryRole("z1-upload-blow-power")?.value ?? "").trim();
  const autoZProbe = Boolean(queryRole("z1-upload-auto-zprobe")?.checked ?? true);
  const xmin = Number(queryRole("z1-upload-xmin")?.value || 0);
  const ymin = Number(queryRole("z1-upload-ymin")?.value || 0);
  const ox = Number(queryRole("z1-upload-ox")?.value || 0);
  const oy = Number(queryRole("z1-upload-oy")?.value || 0);

  if (!pickedFile && !(loadedJob?.loaded && loadedJob?.filename)) {
    setZ1UploadStatus("Select a .nc file (or load one into the monitor first).", "error");
    return;
  }

  state.z1UploadBusy = true;
  const btnOnly = queryRole("btn-z1-upload-only");
  const btnStart = queryRole("btn-z1-upload-start");
  if (btnOnly) btnOnly.disabled = true;
  if (btnStart) btnStart.disabled = true;
  setZ1UploadStatus(startJob ? "Checking MD5, uploading, and starting job…" : "Checking MD5 and uploading to /sd/gcodes/…");

  try {
    let result;
    if (state.standaloneMode) {
      const backend = ensureStandaloneBackend();
      if (!backend || !backend.usb.connected) {
        throw new Error("Connect Makera Z1 via USB WebSerial (or set a Local Server URL) first.");
      }
      let filename;
      let rawBytes;
      if (pickedFile) {
        filename = pickedFile.name;
        rawBytes = new Uint8Array(await pickedFile.arrayBuffer());
      } else {
        filename = loadedJob.filename;
        const entry = backend.jobs.get(filename);
        if (!entry) throw new Error(`Loaded job '${filename}' bytes not found locally`);
        rawBytes = entry.rawBytes;
      }
      result = await backend.submitJobViaUsb(
        {
          filename,
          rawBytes,
          auto_z_probe: autoZProbe,
          xmin,
          ymin,
          z_probe_offset_x: ox,
          z_probe_offset_y: oy,
          auto_blow: autoBlow,
          auto_blow_power: blowPwrRaw ? parseInt(blowPwrRaw, 10) : null,
          start: Boolean(startJob),
        },
        (seq, total) => {
          setZ1UploadStatus(`Uploading over USB: block ${seq}/${total}…`);
        }
      );
      ingestStatus(backend.getStatus());
    } else {
      if (state.pollTimerId !== null) {
        scheduleNextPoll(600);
      }
      let res;
      if (pickedFile) {
        const fd = new FormData();
        fd.append("file", pickedFile, pickedFile.name);
        fd.append("auto_z_probe", autoZProbe ? "true" : "false");
        fd.append("xmin", String(xmin));
        fd.append("ymin", String(ymin));
        fd.append("z_probe_offset_x", String(ox));
        fd.append("z_probe_offset_y", String(oy));
        fd.append("auto_blow", autoBlow ? "true" : "false");
        if (blowPwrRaw) fd.append("auto_blow_power", blowPwrRaw);
        fd.append("start", startJob ? "true" : "false");
        res = await fetch(resolveApiUrl("/api/z1/jobs"), {
          method: "POST",
          headers: buildAuthHeaders(),
          body: fd,
        });
      } else {
        const rawRes = await fetch(
          resolveApiUrl(`/api/monitor/jobs/${encodeURIComponent(loadedJob.filename)}/raw`),
          { cache: "no-store", headers: buildAuthHeaders() }
        );
        if (!rawRes.ok) throw new Error(`Could not read loaded job '${loadedJob.filename}'`);
        const ncText = await rawRes.text();
        const body = {
          filename: loadedJob.filename,
          content: ncText,
          auto_z_probe: autoZProbe,
          xmin,
          ymin,
          z_probe_offset_x: ox,
          z_probe_offset_y: oy,
          auto_blow: autoBlow,
          start: Boolean(startJob),
        };
        if (blowPwrRaw) body.auto_blow_power = parseInt(blowPwrRaw, 10);
        res = await fetch(resolveApiUrl("/api/z1/jobs"), {
          method: "POST",
          headers: buildAuthHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify(body),
        });
      }
      const data = await res.json().catch(() => ({}));
      if (data.cancelled) {
        throw new Error(data.detail || data.error || "Upload cancelled");
      }
      if (!res.ok || data.ok === false) {
        throw new Error(data.detail || data.error || `HTTP ${res.status}`);
      }
      result = data;
      scheduleControlFastPoll(300);
    }

    const upTxt = result.uploaded ? "Uploaded to SD" : "MD5 matched (upload skipped)";
    const stTxt = result.started ? " · Job started!" : " · Ready on SD";
    setZ1UploadStatus(`✓ ${upTxt} (${result.remote_path})${stTxt}`, "ok");
  } catch (err) {
    setZ1UploadStatus(`✕ ${err?.message || err}`, "error");
  } finally {
    state.z1UploadBusy = false;
    if (btnOnly) btnOnly.disabled = false;
    if (btnStart) btnStart.disabled = false;
  }
}

function initStandaloneAndUploadUi() {
  try {
    state.customServerUrl = String(localStorage.getItem("z1_monitor_custom_server_url") || "").trim();
    state.customServerToken = String(localStorage.getItem("z1_monitor_custom_server_token") || "").trim();
  } catch (_) {}

  const inpUrl = queryRole("input-custom-server-url");
  const inpTok = queryRole("input-custom-server-token");
  if (inpUrl && state.customServerUrl) inpUrl.value = state.customServerUrl;
  if (inpTok && state.customServerToken) inpTok.value = state.customServerToken;

  queryRole("btn-usb-connect")?.addEventListener("click", async () => {
    try {
      const backend = ensureStandaloneBackend();
      if (!backend) throw new Error("Standalone WebSerial engine is not loaded.");
      state.standaloneMode = true;
      await backend.usb.connect();
      syncStandaloneUi();
      ingestStatus(backend.getStatus());
      showControlToast("Connected to Makera Z1 over USB WebSerial", "ok");
    } catch (err) {
      if (err?.name === "NotFoundError") return;
      showControlToast(`USB connect failed: ${err?.message || err}`, "error", 4000);
    }
  });

  queryRole("btn-usb-disconnect")?.addEventListener("click", async () => {
    await state.standaloneBackend?.usb?.disconnect?.();
    syncStandaloneUi();
    if (state.standaloneBackend) ingestStatus(state.standaloneBackend.getStatus());
  });

  queryRole("btn-toggle-server-url")?.addEventListener("click", () => {
    const form = queryRole("standalone-server-form");
    if (form) form.hidden = !form.hidden;
  });

  queryRole("btn-connect-custom-server")?.addEventListener("click", async () => {
    const rawUrl = String(queryRole("input-custom-server-url")?.value || "").trim().replace(/\/+$/, "");
    const rawTok = String(queryRole("input-custom-server-token")?.value || "").trim();
    state.customServerUrl = rawUrl;
    state.customServerToken = rawTok;
    try {
      localStorage.setItem("z1_monitor_custom_server_url", rawUrl);
      localStorage.setItem("z1_monitor_custom_server_token", rawTok);
    } catch (_) {}
    state.standaloneMode = false;
    await state.standaloneBackend?.usb?.disconnect?.();
    syncStandaloneUi();
    await pollLoopStep();
    scheduleNextPoll();
  });

  queryRole("btn-use-standalone")?.addEventListener("click", () => {
    state.customServerUrl = "";
    try {
      localStorage.removeItem("z1_monitor_custom_server_url");
    } catch (_) {}
    enterStandaloneMode("Standalone Browser Mode (manual)");
  });

  // Direct Upload & Start Drawer
  const uploadPanel = queryRole("z1-upload-panel");
  queryRole("btn-open-z1-upload")?.addEventListener("click", () => {
    if (uploadPanel) {
      uploadPanel.hidden = !uploadPanel.hidden;
      syncStandaloneUi();
    }
  });
  queryRole("btn-close-z1-upload")?.addEventListener("click", () => {
    if (uploadPanel) uploadPanel.hidden = true;
  });
  const chkZProbe = queryRole("z1-upload-auto-zprobe");
  const probeRow = queryRole("z1-upload-probe-row");
  if (chkZProbe && probeRow) {
    chkZProbe.addEventListener("change", () => {
      probeRow.style.opacity = chkZProbe.checked ? "1" : "0.45";
    });
  }
  queryRole("btn-z1-upload-only")?.addEventListener("click", () => submitZ1DirectJob(false));
  queryRole("btn-z1-upload-start")?.addEventListener("click", () => submitZ1DirectJob(true));
  queryRole("btn-cancel-sd-upload")?.addEventListener("click", () => cancelActiveSdUpload());

  syncStandaloneUi();
}

init();
