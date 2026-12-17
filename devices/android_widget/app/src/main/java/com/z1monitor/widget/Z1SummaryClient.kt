package com.z1monitor.widget

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import javax.net.ssl.HttpsURLConnection

data class Z1ToolSummary(
    val toolLabel: String,
    val name: String,
    val eta: String,
    val statusCode: Int, // 0=upcoming, 1=active, 2=completed
)

data class Z1OpSummary(
    val toolNumber: Int,
    val name: String,
    val etaSec: Int,
    val done: Boolean,
    val active: Boolean,
    val index: Int = 0,
    val pauseAfter: Boolean = false,
    val pauseEligible: Boolean = false,
)

data class Z1SummarySnapshot(
    val reachable: Boolean,
    val connected: Boolean,
    val state: String,
    val pct: Int,
    val job: String,
    val op: String = "",
    val activeTool: Int = 0,
    val toolCount: Int = 0,
    val activeToolName: String = "",
    val rpm: Int = 0,
    val feedMmMin: Int = 0,
    val feedOv: Int = 100,
    val spindleOv: Int = 100,
    val jogOk: Boolean = false,
    val elapSec: Int = 0,
    val remSec: Int,
    val tcWait: Boolean,
    val tcHas: Boolean,
    val tcEtaSec: Int,
    val tcTool: Int,
    val tcName: String = "",
    val tcLeft: Int = 0,
    val spHas: Boolean = false,
    val spEtaSec: Int = 0,
    val spCur: Boolean = false,
    val spCurOk: Boolean = false,
    val spWait: Boolean = false,
    val spSeg: Int = -1,
    val spOp: String = "",
    val wx: Double = 0.0,
    val wy: Double = 0.0,
    val wz: Double = 0.0,
    val xferActive: Boolean = false,
    val xferDir: String = "",        // "upload" | "download"
    val xferStage: String = "",      // "uploading" | "downloading" | "checking_md5" | "starting"
    val xferFile: String = "",
    val xferPct: Int = 0,
    val xferBytesDone: Long = 0L,
    val xferBytesTotal: Long = 0L,
    val xferCancelable: Boolean = false,
    val tools: List<Z1ToolSummary> = emptyList(),
    val ops: List<Z1OpSummary> = emptyList(),
    val viaRemote: Boolean = false,
    val error: String? = null,
    val fetchedAtMs: Long = 0L,
    val sourceEndpoint: String = "",
)

data class PairedKeyEntry(
    val keyId: String,
    val label: String,
    val lastUsedAt: String,
)

data class Z1ActionResult(
    val ok: Boolean,
    val message: String,
    val httpCode: Int = 0,
)

data class EndpointPlan(
    val primaryMode: String,
    val primaryUrl: String,
    val fallbackMode: String? = null,
    val fallbackUrl: String? = null,
    val isLanRecoveryProbe: Boolean = false,
)

data class OpenedEventsStream(
    val conn: HttpURLConnection,
    val viaRemote: Boolean,
    val sourceEndpoint: String,
)

object Z1Prefs {
    private const val PREFS_NAME = "z1_monitor_widget_prefs"
    private const val KEY_SERVER_URL = "server_url"
    private const val KEY_REMOTE_URL = "remote_url"
    private const val KEY_USE_24H = "use_24h"
    private const val KEY_DURATION_FMT = "duration_fmt"
    private const val KEY_ABORT_HOLD_MODE = "abort_hold_mode"
    private const val KEY_CAM_ENHANCE = "cam_enhance"
    private const val KEY_CAM_ZOOM_2X = "cam_zoom_2x"
    private const val KEY_PERSISTENT_NOTIF = "persistent_notif_enabled"
    private const val KEY_NOTIF_PROMOTE_MIN = "notif_promote_minutes"
    private const val KEY_TOOL_ALARM_ENABLED = "tool_change_alarm_enabled"
    private const val KEY_FINISH_ALARM_ENABLED = "job_finish_alarm_enabled"
    private const val KEY_LAST_TOOL_SWAP_KEY = "notif_last_tool_swap_key"
    private const val KEY_LAST_ACTIVE_SEEN_MS = "notif_last_active_seen_ms"
    private const val KEY_PINNED_FP = "pinned_tls_fp"
    private const val KEY_PAIRED_LAN = "paired_lan_url"
    private const val KEY_AUTH_TOKEN = "auth_token"
    private const val KEY_TOKEN_EXP = "auth_token_exp"

    private const val KEY_ACTIVE_ENDPOINT = "active_endpoint"
    private const val KEY_ACTIVE_ENDPOINT_AT_MS = "active_endpoint_at_ms"
    private const val KEY_LAST_LAN_PROBE_AT_MS = "last_lan_probe_at_ms"
    private const val KEY_LAST_SEEN_ON_WIFI = "last_seen_on_wifi"

    private const val KEY_CACHED_SUMMARY_JSON = "cached_summary_json"
    private const val KEY_CACHED_FETCHED_AT_MS = "cached_fetched_at_ms"
    private const val KEY_CACHED_VIA_REMOTE = "cached_via_remote"
    private const val KEY_CACHED_SOURCE_ENDPOINT = "cached_source_endpoint"

    private const val KEY_LAST_FETCH_SUCCESS = "last_fetch_success"
    private const val KEY_LAST_FETCH_ERROR = "last_fetch_error"
    private const val KEY_LAST_FETCH_ATTEMPT_AT_MS = "last_fetch_attempt_at_ms"
    private const val KEY_LAST_LOST_SINCE_AT_MS = "last_lost_since_at_ms"
    private const val KEY_LAST_ATTEMPTED_ENDPOINT = "last_attempted_endpoint"

    const val DEFAULT_SERVER_URL = "http://192.168.1.100:8421"

    const val ENDPOINT_LOCAL = "local"
    const val ENDPOINT_REMOTE = "remote"
    const val LAN_RECOVERY_PROBE_INTERVAL_MS = 300_000L // 5 min gentle probe when sticky on Remote + Wi-Fi

    const val FMT_HMS_LETTERS = "hms_letters" // 12m34s / 1h05m34s
    const val FMT_COLON = "colon"             // 12:34 / 1:05:34
    const val FMT_HM_COMPACT = "hm_compact"   // 12m / 1h05m

    fun normalizeServerUrl(raw: String?, defaultScheme: String = "http"): String {
        var cleaned = (raw ?: "").trim().trimEnd('/')
        if (cleaned.isEmpty()) return ""
        if (!cleaned.startsWith("http://", ignoreCase = true) &&
            !cleaned.startsWith("https://", ignoreCase = true)
        ) {
            cleaned = "$defaultScheme://$cleaned"
        }
        return cleaned
    }

    fun getServerUrl(context: Context): String {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val v = normalizeServerUrl(prefs.getString(KEY_SERVER_URL, DEFAULT_SERVER_URL), "http")
        return v.ifEmpty { DEFAULT_SERVER_URL }
    }

    fun getRemoteUrl(context: Context): String {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        return normalizeServerUrl(prefs.getString(KEY_REMOTE_URL, ""), "https")
    }

    fun getPinnedFingerprint(context: Context): String {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_PINNED_FP, "")
            .orEmpty()
    }

    fun getPairedLanUrl(context: Context): String {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_PAIRED_LAN, "")
            .orEmpty()
    }

    fun isRemoteConfigured(context: Context): Boolean {
        return getRemoteUrl(context).isNotEmpty() && getPinnedFingerprint(context).length == 64
    }

    fun getActiveEndpoint(context: Context): String {
        val raw = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_ACTIVE_ENDPOINT, "")
            .orEmpty()
        return when (raw) {
            ENDPOINT_LOCAL, ENDPOINT_REMOTE -> raw
            else -> ""
        }
    }

    fun getActiveEndpointAtMs(context: Context): Long {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getLong(KEY_ACTIVE_ENDPOINT_AT_MS, 0L)
    }

    fun getLastLanProbeAtMs(context: Context): Long {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getLong(KEY_LAST_LAN_PROBE_AT_MS, 0L)
    }

    fun getLastSeenOnWifi(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_LAST_SEEN_ON_WIFI, true)
    }

    fun updateWifiObservation(
        context: Context,
        onWifi: Boolean,
        probedLanAtMs: Long? = null,
    ) {
        val editor = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_LAST_SEEN_ON_WIFI, onWifi)
        if (probedLanAtMs != null) {
            editor.putLong(KEY_LAST_LAN_PROBE_AT_MS, probedLanAtMs)
        }
        editor.commit()
    }

    fun isEffectiveRemote(context: Context, fallbackViaRemote: Boolean = false): Boolean {
        if (!isRemoteConfigured(context)) return false
        if (!Z1SummaryClient.isOnWifi(context)) return true
        return when (getActiveEndpoint(context)) {
            ENDPOINT_REMOTE -> true
            ENDPOINT_LOCAL -> false
            else -> fallbackViaRemote
        }
    }

    fun getEffectiveEndpointUrl(context: Context, fallbackViaRemote: Boolean = false): String {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        if (isEffectiveRemote(context, fallbackViaRemote)) {
            return getRemoteUrl(context)
        }
        val lastAttempt = prefs.getString(KEY_LAST_ATTEMPTED_ENDPOINT, "").orEmpty()
        if (lastAttempt.isNotEmpty() && !Z1SummaryClient.isOnWifi(context) && getRemoteUrl(context).isNotEmpty()) {
            return getRemoteUrl(context)
        }
        return getServerUrl(context)
    }

    fun recordSuccessfulFetch(
        context: Context,
        rawJson: String,
        viaRemote: Boolean,
        sourceEndpoint: String,
        nowMs: Long,
        onWifi: Boolean,
    ) {
        val mode = if (viaRemote) ENDPOINT_REMOTE else ENDPOINT_LOCAL
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_ACTIVE_ENDPOINT, mode)
            .putLong(KEY_ACTIVE_ENDPOINT_AT_MS, nowMs)
            .putString(KEY_CACHED_SUMMARY_JSON, rawJson)
            .putLong(KEY_CACHED_FETCHED_AT_MS, nowMs)
            .putBoolean(KEY_CACHED_VIA_REMOTE, viaRemote)
            .putString(KEY_CACHED_SOURCE_ENDPOINT, sourceEndpoint)
            .putBoolean(KEY_LAST_FETCH_SUCCESS, true)
            .putString(KEY_LAST_FETCH_ERROR, "")
            .putLong(KEY_LAST_FETCH_ATTEMPT_AT_MS, nowMs)
            .putLong(KEY_LAST_LOST_SINCE_AT_MS, 0L)
            .putString(KEY_LAST_ATTEMPTED_ENDPOINT, sourceEndpoint)
            .putBoolean(KEY_LAST_SEEN_ON_WIFI, onWifi)
            .commit()
    }

    fun recordFailedFetch(
        context: Context,
        error: String?,
        attemptedMode: String,
        attemptedEndpoint: String,
        nowMs: Long,
        onWifi: Boolean,
    ) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val prevLostSince = prefs.getLong(KEY_LAST_LOST_SINCE_AT_MS, 0L)
        val prevActive = getActiveEndpoint(context)
        val editor = prefs.edit()
            .putBoolean(KEY_LAST_FETCH_SUCCESS, false)
            .putString(KEY_LAST_FETCH_ERROR, error.orEmpty())
            .putLong(KEY_LAST_FETCH_ATTEMPT_AT_MS, nowMs)
            .putLong(KEY_LAST_LOST_SINCE_AT_MS, if (prevLostSince > 0L) prevLostSince else nowMs)
            .putString(KEY_LAST_ATTEMPTED_ENDPOINT, attemptedEndpoint)
            .putBoolean(KEY_LAST_SEEN_ON_WIFI, onWifi)
        if (attemptedMode == ENDPOINT_REMOTE && (prevActive.isEmpty() || !onWifi)) {
            editor.putString(KEY_ACTIVE_ENDPOINT, ENDPOINT_REMOTE)
            editor.putLong(KEY_ACTIVE_ENDPOINT_AT_MS, nowMs)
        }
        editor.commit()
    }

    fun getCachedSnapshot(context: Context): Z1SummarySnapshot? {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val raw = prefs.getString(KEY_CACHED_SUMMARY_JSON, "").orEmpty()
        if (raw.isBlank()) return null
        val fetchedAtMs = prefs.getLong(KEY_CACHED_FETCHED_AT_MS, 0L)
        val viaRemote = prefs.getBoolean(KEY_CACHED_VIA_REMOTE, false)
        val sourceEndpoint = prefs.getString(KEY_CACHED_SOURCE_ENDPOINT, "").orEmpty()
        return try {
            Z1SummaryClient.parseSummary(
                body = raw,
                viaRemote = viaRemote,
                fetchedAtMs = fetchedAtMs,
                sourceEndpoint = sourceEndpoint,
            )
        } catch (_: Exception) {
            null
        }
    }

    fun wasLastFetchSuccess(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_LAST_FETCH_SUCCESS, true)
    }

    fun getLastFetchError(context: Context): String {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_LAST_FETCH_ERROR, "")
            .orEmpty()
    }

    fun getLastLostSinceMs(context: Context): Long {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getLong(KEY_LAST_LOST_SINCE_AT_MS, 0L)
    }

    fun getValidToken(context: Context): String {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val tok = prefs.getString(KEY_AUTH_TOKEN, "").orEmpty()
        val exp = prefs.getLong(KEY_TOKEN_EXP, 0L)
        return if (tok.isNotEmpty() && exp > System.currentTimeMillis() + 30_000L) tok else ""
    }

    fun isUse24h(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_USE_24H, false)
    }

    fun isAbortHoldMode(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_ABORT_HOLD_MODE, false)
    }

    fun setAbortHoldMode(context: Context, holdMode: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_ABORT_HOLD_MODE, holdMode)
            .apply()
    }

    fun isCameraEnhance(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_CAM_ENHANCE, false)
    }

    fun setCameraEnhance(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_CAM_ENHANCE, enabled)
            .apply()
    }

    fun isCameraZoom2x(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_CAM_ZOOM_2X, false)
    }

    fun isPersistentNotifEnabled(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_PERSISTENT_NOTIF, true)
    }

    fun setPersistentNotifEnabled(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_PERSISTENT_NOTIF, enabled)
            .apply()
    }

    /**
     * Threshold in minutes before the next tool change or job finish at which the
     * persistent notification automatically promotes from Silent (`IMPORTANCE_LOW`)
     * to Prominent (`IMPORTANCE_DEFAULT`, silent sound/vibe, Clock-timer style):
     *   -1 = Always prominent
     *    0 = Always silent
     *   >0 = Promote when <= N minutes remain (default: 10 min)
     */
    fun getNotifPromoteMinutes(context: Context): Int {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getInt(KEY_NOTIF_PROMOTE_MIN, 10)
    }

    fun setNotifPromoteMinutes(context: Context, minutes: Int) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putInt(KEY_NOTIF_PROMOTE_MIN, minutes)
            .apply()
    }

    fun isToolChangeAlarmEnabled(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_TOOL_ALARM_ENABLED, true)
    }

    fun setToolChangeAlarmEnabled(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_TOOL_ALARM_ENABLED, enabled)
            .apply()
    }

    fun isJobFinishAlarmEnabled(context: Context): Boolean {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getBoolean(KEY_FINISH_ALARM_ENABLED, false)
    }

    fun setJobFinishAlarmEnabled(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_FINISH_ALARM_ENABLED, enabled)
            .apply()
    }

    fun getLastToolSwapKey(context: Context): String {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_LAST_TOOL_SWAP_KEY, "")
            .orEmpty()
    }

    fun setLastToolSwapKey(context: Context, key: String) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_LAST_TOOL_SWAP_KEY, key)
            .apply()
    }

    fun getLastActiveSeenMs(context: Context): Long {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getLong(KEY_LAST_ACTIVE_SEEN_MS, 0L)
    }

    fun setLastActiveSeenMs(context: Context, epochMs: Long) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putLong(KEY_LAST_ACTIVE_SEEN_MS, epochMs)
            .apply()
    }

    fun setCameraZoom2x(context: Context, enabled: Boolean) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putBoolean(KEY_CAM_ZOOM_2X, enabled)
            .apply()
    }

    fun getDurationFormat(context: Context): String {
        val raw = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_DURATION_FMT, FMT_HMS_LETTERS)
            .orEmpty()
        return when (raw) {
            FMT_COLON, FMT_HM_COMPACT -> raw
            else -> FMT_HMS_LETTERS
        }
    }

    fun saveSettings(
        context: Context,
        serverUrl: String,
        remoteUrl: String,
        use24h: Boolean,
        durationFormat: String = FMT_HMS_LETTERS,
    ) {
        val prevLan = getServerUrl(context)
        val prevRemote = getRemoteUrl(context)
        val normLan = normalizeServerUrl(serverUrl, "http").ifEmpty { DEFAULT_SERVER_URL }
        val normRemote = normalizeServerUrl(remoteUrl, "https")
        val editor = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_SERVER_URL, normLan)
            .putString(KEY_REMOTE_URL, normRemote)
            .putBoolean(KEY_USE_24H, use24h)
            .putString(KEY_DURATION_FMT, durationFormat)
        if (normLan != prevLan || normRemote != prevRemote) {
            editor.putLong(KEY_LAST_LAN_PROBE_AT_MS, 0L)
        }
        if (normRemote.isEmpty()) {
            editor.putString(KEY_ACTIVE_ENDPOINT, ENDPOINT_LOCAL)
        }
        editor.apply()
    }

    fun saveRemoteUrlIfEmpty(context: Context, suggestedRemoteUrl: String) {
        val clean = normalizeServerUrl(suggestedRemoteUrl, "https")
        if (clean.isEmpty()) return
        if (getRemoteUrl(context).isEmpty()) {
            context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_REMOTE_URL, clean)
                .apply()
        }
    }

    fun savePairing(context: Context, lanUrl: String, fingerprintSha256: String) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_PAIRED_LAN, lanUrl)
            .putString(KEY_PINNED_FP, fingerprintSha256)
            .apply()
    }

    fun saveToken(context: Context, token: String, expiresInSec: Long) {
        val expMs = System.currentTimeMillis() + (expiresInSec.coerceAtLeast(60L) * 1000L)
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_AUTH_TOKEN, token)
            .putLong(KEY_TOKEN_EXP, expMs)
            .apply()
    }

    fun clearToken(context: Context) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .remove(KEY_AUTH_TOKEN)
            .remove(KEY_TOKEN_EXP)
            .apply()
    }
}

object Z1SummaryClient {
    private fun openConnection(
        fullUrl: String,
        method: String,
        pinnedFp: String? = null,
        bearerToken: String? = null,
        connectTimeoutMs: Int = 2000,
        readTimeoutMs: Int = 3000,
    ): HttpURLConnection {
        val conn = URL(fullUrl).openConnection() as HttpURLConnection
        if (conn is HttpsURLConnection && !pinnedFp.isNullOrBlank()) {
            val (factory, verifier) = Z1KeystoreAuth.createPinnedSslSocketFactory(pinnedFp)
            conn.sslSocketFactory = factory
            conn.hostnameVerifier = verifier
        }
        conn.requestMethod = method
        conn.connectTimeout = connectTimeoutMs
        conn.readTimeout = readTimeoutMs
        conn.useCaches = false
        conn.setRequestProperty("X-Z1-UI", "0")
        conn.setRequestProperty("X-Z1-Device", "android")
        conn.setRequestProperty("Cache-Control", "no-store")
        if (pinnedFp.isNullOrBlank()) {
            conn.setRequestProperty("X-Z1-Notify-Port", Z1UdpPushListener.DEFAULT_NOTIFY_PORT.toString())
        }
        if (!bearerToken.isNullOrBlank()) {
            conn.setRequestProperty("Authorization", "Bearer $bearerToken")
        }
        return conn
    }

    private fun readBody(conn: HttpURLConnection): String {
        val stream = if (conn.responseCode in 200..299) conn.inputStream else conn.errorStream
        if (stream == null) return ""
        return BufferedReader(InputStreamReader(stream, Charsets.UTF_8)).use { it.readText() }
    }

    private fun postJson(
        fullUrl: String,
        payload: JSONObject,
        pinnedFp: String? = null,
        bearerToken: String? = null,
        connectTimeoutMs: Int = 2000,
        readTimeoutMs: Int = 3000,
    ): Pair<Int, String> {
        var conn: HttpURLConnection? = null
        return try {
            conn = openConnection(
                fullUrl = fullUrl,
                method = "POST",
                pinnedFp = pinnedFp,
                bearerToken = bearerToken,
                connectTimeoutMs = connectTimeoutMs,
                readTimeoutMs = readTimeoutMs,
            )
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use {
                it.write(payload.toString())
                it.flush()
            }
            conn.responseCode to readBody(conn)
        } finally {
            conn?.disconnect()
        }
    }

    fun pairOverLan(context: Context, lanBaseUrl: String): Boolean {
        return try {
            val req = JSONObject()
                .put("public_key_spki_b64", Z1KeystoreAuth.getPublicKeySpkiB64())
                .put("label", Z1KeystoreAuth.getDeviceLabel())
                .put("device_id", Z1KeystoreAuth.getKeyId())
            val (code, body) = postJson("$lanBaseUrl/api/monitor/auth/pair", req)
            if (code in 200..299) {
                val obj = JSONObject(body)
                val fp = obj.optString("tls_fingerprint_sha256", "")
                val suggested = obj.optString("suggested_remote_url", "")
                if (suggested.isNotEmpty()) {
                    Z1Prefs.saveRemoteUrlIfEmpty(context, suggested)
                }
                if (fp.length == 64) {
                    Z1Prefs.savePairing(context, lanBaseUrl, fp)
                    return true
                }
            }
            false
        } catch (_: Exception) {
            false
        }
    }

    private fun authenticateRemote(
        context: Context,
        remoteBaseUrl: String,
        pinnedFp: String,
    ): String? {
        val keyId = Z1KeystoreAuth.getKeyId()
        val chReq = JSONObject()
            .put("key_id", keyId)
            .put("public_key_spki_b64", Z1KeystoreAuth.getPublicKeySpkiB64())
        val (chCode, chBody) = postJson("$remoteBaseUrl/api/monitor/auth/challenge", chReq, pinnedFp)
        if (chCode !in 200..299) {
            return null
        }
        val chObj = JSONObject(chBody)
        val cid = chObj.optString("challenge_id", "")
        val nonce = chObj.optString("nonce", "")
        if (cid.isEmpty() || nonce.isEmpty()) return null

        val sigB64 = Z1KeystoreAuth.signChallenge(cid, nonce)
        val verReq = JSONObject()
            .put("challenge_id", cid)
            .put("key_id", keyId)
            .put("signature_b64", sigB64)
        val (verCode, verBody) = postJson("$remoteBaseUrl/api/monitor/auth/verify", verReq, pinnedFp)
        if (verCode !in 200..299) {
            return null
        }
        val verObj = JSONObject(verBody)
        val token = verObj.optString("token", "")
        val expSec = verObj.optLong("expires_in", 3600L)
        if (token.isNotEmpty()) {
            Z1Prefs.saveToken(context, token, expSec)
            return token
        }
        return null
    }

    fun parseSummary(
        body: String,
        viaRemote: Boolean,
        fetchedAtMs: Long = System.currentTimeMillis(),
        sourceEndpoint: String = "",
    ): Z1SummarySnapshot {
        val obj = JSONObject(body)
        val toolsArr = obj.optJSONArray("tools") ?: JSONArray()
        val toolsList = mutableListOf<Z1ToolSummary>()
        for (i in 0 until toolsArr.length()) {
            val t = toolsArr.optJSONObject(i) ?: continue
            toolsList.add(
                Z1ToolSummary(
                    toolLabel = t.optString("t", ""),
                    name = t.optString("name", ""),
                    eta = t.optString("eta", "--"),
                    statusCode = t.optInt("st", 0),
                )
            )
        }
        val opsArr = obj.optJSONArray("ops") ?: JSONArray()
        val opsList = mutableListOf<Z1OpSummary>()
        for (i in 0 until opsArr.length()) {
            val o = opsArr.optJSONObject(i) ?: continue
            opsList.add(
                Z1OpSummary(
                    toolNumber = o.optInt("t", 0),
                    name = o.optString("name", ""),
                    etaSec = o.optInt("eta", 0).coerceAtLeast(0),
                    done = o.optBoolean("done", false),
                    active = o.optBoolean("active", false),
                    index = o.optInt("i", i),
                    pauseAfter = o.optBoolean("pa", false),
                    pauseEligible = o.optBoolean("pe", false),
                )
            )
        }
        val connected = obj.optBoolean("m", false)
        val stateStr = obj.optString("st", "Idle")
        val stateLow = stateStr.lowercase(Locale.US)
        val rpmVal = obj.optInt("rpm", 0)
        val defaultJogOk = connected && rpmVal < 10 &&
            stateLow in setOf("idle", "check", "jog", "hold", "pause")

        val sdXferObj = obj.optJSONObject("sd_transfer")
        val xferActive: Boolean
        val xferDir: String
        val xferStage: String
        val xferFile: String
        val xferPct: Int
        val xferBytesDone: Long
        val xferBytesTotal: Long
        val xferCancelable: Boolean

        if (sdXferObj != null) {
            xferActive = sdXferObj.optBoolean("active", false)
            if (xferActive) {
                val rawDir = sdXferObj.optString("direction", "download").trim().lowercase(Locale.US)
                xferDir = if (rawDir == "upload" || rawDir == "ul") "upload" else "download"
                xferStage = sdXferObj.optString("stage", "").trim().ifEmpty {
                    if (xferDir == "upload") "uploading" else "downloading"
                }
                xferFile = if (sdXferObj.isNull("filename")) "" else sdXferObj.optString("filename", "")
                xferPct = Math.round(sdXferObj.optDouble("pct", 0.0)).toInt().coerceIn(0, 100)
                val doneTrans = sdXferObj.optLong("bytes_transferred", -1L)
                xferBytesDone = (if (doneTrans >= 0L) doneTrans else sdXferObj.optLong("bytes_downloaded", 0L))
                    .coerceAtLeast(0L)
                xferBytesTotal = sdXferObj.optLong("bytes_total", 0L).coerceAtLeast(0L)
                xferCancelable = sdXferObj.optBoolean("cancelable", false)
            } else {
                xferDir = ""
                xferStage = ""
                xferFile = ""
                xferPct = 0
                xferBytesDone = 0L
                xferBytesTotal = 0L
                xferCancelable = false
            }
        } else {
            xferActive = obj.optBoolean("xfer", false)
            if (xferActive) {
                val rawDir = obj.optString("xfer_dir", "dl").trim().lowercase(Locale.US)
                xferDir = if (rawDir == "ul" || rawDir == "upload") "upload" else "download"
                xferStage = obj.optString("xfer_stage", "").trim().ifEmpty {
                    if (xferDir == "upload") "uploading" else "downloading"
                }
                xferFile = obj.optString("xfer_file", "")
                xferPct = obj.optInt("xfer_pct", 0).coerceIn(0, 100)
                xferBytesDone = obj.optLong("xfer_done", 0L).coerceAtLeast(0L)
                xferBytesTotal = obj.optLong("xfer_tot", 0L).coerceAtLeast(0L)
                val stageLow = xferStage.lowercase(Locale.US)
                xferCancelable = if (obj.has("xfer_cancelable")) {
                    obj.optBoolean("xfer_cancelable", false)
                } else {
                    xferDir == "upload" && stageLow != "starting" && stageLow != "completed"
                }
            } else {
                xferDir = ""
                xferStage = ""
                xferFile = ""
                xferPct = 0
                xferBytesDone = 0L
                xferBytesTotal = 0L
                xferCancelable = false
            }
        }

        return Z1SummarySnapshot(
            reachable = true,
            connected = connected,
            state = stateStr,
            pct = obj.optInt("pct", 0).coerceIn(0, 100),
            job = obj.optString("job", ""),
            op = obj.optString("op", ""),
            activeTool = obj.optInt("t", 0),
            toolCount = obj.optInt("tt", 0),
            activeToolName = obj.optString("t_name", ""),
            rpm = obj.optInt("rpm", 0),
            feedMmMin = obj.optInt("fmm", 0),
            feedOv = obj.optInt("ov", 100),
            spindleOv = obj.optInt("sov", 100),
            jogOk = if (obj.has("jog_ok")) obj.optBoolean("jog_ok", defaultJogOk) else defaultJogOk,
            elapSec = obj.optInt("elap", 0).coerceAtLeast(0),
            remSec = obj.optInt("rem", 0).coerceAtLeast(0),
            tcWait = obj.optBoolean("tc_wait", false),
            tcHas = obj.optBoolean("tc_has", false),
            tcEtaSec = obj.optInt("tc_eta", 0).coerceAtLeast(0),
            tcTool = obj.optInt("tc_t", 0),
            tcName = obj.optString("tc_name", ""),
            tcLeft = obj.optInt("tc_left", 0),
            spHas = obj.optBoolean("sp_has", false),
            spEtaSec = obj.optInt("sp_eta", 0).coerceAtLeast(0),
            spCur = obj.optBoolean("sp_cur", false),
            spCurOk = obj.optBoolean("sp_cur_ok", false),
            spWait = obj.optBoolean("sp_wait", false),
            spSeg = obj.optInt("sp_seg", -1),
            spOp = obj.optString("sp_op", ""),
            wx = obj.optDouble("wx", 0.0),
            wy = obj.optDouble("wy", 0.0),
            wz = obj.optDouble("wz", 0.0),
            xferActive = xferActive,
            xferDir = xferDir,
            xferStage = xferStage,
            xferFile = xferFile,
            xferPct = xferPct,
            xferBytesDone = xferBytesDone,
            xferBytesTotal = xferBytesTotal,
            xferCancelable = xferCancelable,
            tools = toolsList,
            ops = opsList,
            viaRemote = viaRemote,
            fetchedAtMs = fetchedAtMs,
            sourceEndpoint = sourceEndpoint,
        )
    }

    fun isPrivateLanUrl(rawUrl: String): Boolean {
        val cleaned = Z1Prefs.normalizeServerUrl(rawUrl, "http")
        if (cleaned.isEmpty()) return true
        val host = try {
            (URI(cleaned).host ?: "").trim('[', ']').lowercase(Locale.US)
        } catch (_: Exception) {
            ""
        }
        if (host.isEmpty()) return true
        if (host == "localhost" ||
            host.startsWith("127.") ||
            host.startsWith("10.") ||
            host.startsWith("192.168.") ||
            host.startsWith("169.254.") ||
            host.startsWith("fe80:") ||
            host.startsWith("fc") ||
            host.startsWith("fd") ||
            host.endsWith(".local") ||
            host.endsWith(".lan") ||
            host.endsWith(".home") ||
            host.endsWith(".internal") ||
            !host.contains('.')
        ) {
            return true
        }
        if (host.startsWith("172.")) {
            val parts = host.split('.')
            val second = parts.getOrNull(1)?.toIntOrNull()
            if (second != null && second in 16..31) {
                return true
            }
        }
        return false
    }

    fun buildEndpointPlan(
        lanUrl: String,
        remoteUrl: String,
        pinnedFp: String,
        activeEndpoint: String,
        onWifi: Boolean,
        hasVpn: Boolean,
        nowMs: Long,
        lastLanProbeMs: Long,
        lastSeenOnWifi: Boolean,
        preferLanProbe: Boolean = false,
    ): EndpointPlan {
        val remoteConfigured = remoteUrl.isNotEmpty() && pinnedFp.length == 64
        if (!remoteConfigured) {
            return EndpointPlan(
                primaryMode = Z1Prefs.ENDPOINT_LOCAL,
                primaryUrl = lanUrl,
            )
        }

        // Not on Wi-Fi/Ethernet (e.g., cellular data): try Remote immediately without wasting LAN timeout.
        if (!onWifi) {
            val canTryLanOverVpn = hasVpn || !isPrivateLanUrl(lanUrl)
            return EndpointPlan(
                primaryMode = Z1Prefs.ENDPOINT_REMOTE,
                primaryUrl = remoteUrl,
                fallbackMode = if (canTryLanOverVpn) Z1Prefs.ENDPOINT_LOCAL else null,
                fallbackUrl = if (canTryLanOverVpn) lanUrl else null,
            )
        }

        // On Wi-Fi: explicit user Save & Pair or normally sticky on Local LAN.
        if (preferLanProbe || activeEndpoint != Z1Prefs.ENDPOINT_REMOTE) {
            return EndpointPlan(
                primaryMode = Z1Prefs.ENDPOINT_LOCAL,
                primaryUrl = lanUrl,
                fallbackMode = Z1Prefs.ENDPOINT_REMOTE,
                fallbackUrl = remoteUrl,
            )
        }

        // Sticky on Remote while on Wi-Fi:
        // Only gently probe LAN if Wi-Fi just reconnected (was previously off Wi-Fi)
        // or the periodic recovery probe interval has elapsed.
        val wifiJustReturned = !lastSeenOnWifi
        val probeDue = lastLanProbeMs <= 0L ||
            (nowMs - lastLanProbeMs) >= Z1Prefs.LAN_RECOVERY_PROBE_INTERVAL_MS
        if (wifiJustReturned || probeDue) {
            return EndpointPlan(
                primaryMode = Z1Prefs.ENDPOINT_LOCAL,
                primaryUrl = lanUrl,
                fallbackMode = Z1Prefs.ENDPOINT_REMOTE,
                fallbackUrl = remoteUrl,
                isLanRecoveryProbe = true,
            )
        }

        // Otherwise stay sticky on Remote first (e.g., reopening app on external Wi-Fi),
        // with LAN as immediate fallback if Remote fails (e.g., returned home without hairpin NAT).
        return EndpointPlan(
            primaryMode = Z1Prefs.ENDPOINT_REMOTE,
            primaryUrl = remoteUrl,
            fallbackMode = Z1Prefs.ENDPOINT_LOCAL,
            fallbackUrl = lanUrl,
        )
    }

    private fun tryFetchLan(
        context: Context,
        lanUrl: String,
        remoteUrl: String,
        pinnedFp: String,
        onWifi: Boolean,
        isProbe: Boolean,
    ): Pair<Z1SummarySnapshot?, String?> {
        var conn: HttpURLConnection? = null
        return try {
            val connectMs = if (isProbe) 800 else 1300
            val readMs = if (isProbe) 1500 else 2000
            conn = openConnection(
                "$lanUrl/api/monitor/summary",
                "GET",
                connectTimeoutMs = connectMs,
                readTimeoutMs = readMs,
            )
            val code = conn.responseCode
            if (code in 200..299) {
                val rawBody = readBody(conn)
                val nowMs = System.currentTimeMillis()
                val snap = parseSummary(
                    body = rawBody,
                    viaRemote = false,
                    fetchedAtMs = nowMs,
                    sourceEndpoint = lanUrl,
                )
                if (pinnedFp.isEmpty() || Z1Prefs.getPairedLanUrl(context) != lanUrl || remoteUrl.isEmpty()) {
                    pairOverLan(context, lanUrl)
                }
                Z1Prefs.recordSuccessfulFetch(
                    context = context,
                    rawJson = rawBody,
                    viaRemote = false,
                    sourceEndpoint = lanUrl,
                    nowMs = nowMs,
                    onWifi = onWifi,
                )
                snap to null
            } else {
                null to "LAN HTTP $code"
            }
        } catch (exc: Exception) {
            null to (exc.message ?: exc.javaClass.simpleName)
        } finally {
            conn?.disconnect()
        }
    }

    private fun tryFetchRemote(
        context: Context,
        remoteUrl: String,
        pinnedFp: String,
        onWifi: Boolean,
    ): Pair<Z1SummarySnapshot?, String?> {
        if (remoteUrl.isEmpty() || pinnedFp.length != 64) {
            return null to "Remote not paired"
        }
        return try {
            var token = Z1Prefs.getValidToken(context)
            if (token.isEmpty()) {
                token = authenticateRemote(context, remoteUrl, pinnedFp).orEmpty()
            }
            if (token.isEmpty()) {
                return null to "Remote auth failed (pair on LAN first)"
            }
            var rConn = openConnection(
                "$remoteUrl/api/monitor/summary",
                "GET",
                pinnedFp = pinnedFp,
                bearerToken = token,
                connectTimeoutMs = 3000,
                readTimeoutMs = 3500,
            )
            try {
                var rCode = rConn.responseCode
                if (rCode == 401) {
                    rConn.disconnect()
                    Z1Prefs.clearToken(context)
                    token = authenticateRemote(context, remoteUrl, pinnedFp).orEmpty()
                    if (token.isEmpty()) {
                        return null to "Remote key rejected/revoked"
                    }
                    rConn = openConnection(
                        "$remoteUrl/api/monitor/summary",
                        "GET",
                        pinnedFp = pinnedFp,
                        bearerToken = token,
                        connectTimeoutMs = 3000,
                        readTimeoutMs = 3500,
                    )
                    rCode = rConn.responseCode
                }
                if (rCode in 200..299) {
                    val rawBody = readBody(rConn)
                    val nowMs = System.currentTimeMillis()
                    val snap = parseSummary(
                        body = rawBody,
                        viaRemote = true,
                        fetchedAtMs = nowMs,
                        sourceEndpoint = remoteUrl,
                    )
                    Z1Prefs.recordSuccessfulFetch(
                        context = context,
                        rawJson = rawBody,
                        viaRemote = true,
                        sourceEndpoint = remoteUrl,
                        nowMs = nowMs,
                        onWifi = onWifi,
                    )
                    snap to null
                } else {
                    null to "Remote HTTP $rCode"
                }
            } finally {
                rConn.disconnect()
            }
        } catch (exc: Exception) {
            null to "Remote: ${exc.message ?: exc.javaClass.simpleName}"
        }
    }

    fun fetchSummary(context: Context, preferLanProbe: Boolean = false): Z1SummarySnapshot {
        val lanUrl = Z1Prefs.getServerUrl(context)
        val remoteUrl = Z1Prefs.getRemoteUrl(context)
        val pinnedFp = Z1Prefs.getPinnedFingerprint(context)
        val activeEndpoint = Z1Prefs.getActiveEndpoint(context)
        val onWifi = isOnWifi(context)
        val hasVpn = hasVpnTransport(context)
        val nowMs = System.currentTimeMillis()
        val lastLanProbeMs = Z1Prefs.getLastLanProbeAtMs(context)
        val lastSeenOnWifi = Z1Prefs.getLastSeenOnWifi(context)

        val plan = buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = pinnedFp,
            activeEndpoint = activeEndpoint,
            onWifi = onWifi,
            hasVpn = hasVpn,
            nowMs = nowMs,
            lastLanProbeMs = lastLanProbeMs,
            lastSeenOnWifi = lastSeenOnWifi,
            preferLanProbe = preferLanProbe,
        )

        if (plan.isLanRecoveryProbe) {
            Z1Prefs.updateWifiObservation(context, onWifi = onWifi, probedLanAtMs = nowMs)
        }

        val (primarySnap, primaryErr) = if (plan.primaryMode == Z1Prefs.ENDPOINT_REMOTE) {
            tryFetchRemote(context, remoteUrl, pinnedFp, onWifi)
        } else {
            tryFetchLan(context, lanUrl, remoteUrl, pinnedFp, onWifi, isProbe = plan.isLanRecoveryProbe)
        }
        if (primarySnap != null) {
            return primarySnap
        }

        if (plan.fallbackMode != null) {
            val (fallbackSnap, fallbackErr) = if (plan.fallbackMode == Z1Prefs.ENDPOINT_REMOTE) {
                tryFetchRemote(context, remoteUrl, pinnedFp, onWifi)
            } else {
                tryFetchLan(context, lanUrl, remoteUrl, pinnedFp, onWifi, isProbe = false)
            }
            if (fallbackSnap != null) {
                if (plan.primaryMode == Z1Prefs.ENDPOINT_LOCAL &&
                    plan.fallbackMode == Z1Prefs.ENDPOINT_REMOTE &&
                    onWifi
                ) {
                    Z1Prefs.updateWifiObservation(
                        context,
                        onWifi = true,
                        probedLanAtMs = System.currentTimeMillis(),
                    )
                }
                return fallbackSnap
            }

            val remoteConfigured = remoteUrl.isNotEmpty() && pinnedFp.length == 64
            val preferRemoteContext = remoteConfigured && (!onWifi || activeEndpoint == Z1Prefs.ENDPOINT_REMOTE)
            val authMode = if (preferRemoteContext) Z1Prefs.ENDPOINT_REMOTE else Z1Prefs.ENDPOINT_LOCAL
            val authUrl = if (authMode == Z1Prefs.ENDPOINT_REMOTE) remoteUrl else lanUrl
            val authErr = if (authMode == plan.primaryMode) primaryErr else fallbackErr
            Z1Prefs.recordFailedFetch(
                context = context,
                error = authErr,
                attemptedMode = authMode,
                attemptedEndpoint = authUrl,
                nowMs = System.currentTimeMillis(),
                onWifi = onWifi,
            )
            return offlineSnapshot(
                error = authErr,
                viaRemote = (authMode == Z1Prefs.ENDPOINT_REMOTE),
                sourceEndpoint = authUrl,
            )
        }

        Z1Prefs.recordFailedFetch(
            context = context,
            error = primaryErr,
            attemptedMode = plan.primaryMode,
            attemptedEndpoint = plan.primaryUrl,
            nowMs = System.currentTimeMillis(),
            onWifi = onWifi,
        )
        return offlineSnapshot(
            error = primaryErr,
            viaRemote = (plan.primaryMode == Z1Prefs.ENDPOINT_REMOTE),
            sourceEndpoint = plan.primaryUrl,
        )
    }

    private fun extractErrorDetail(body: String, fallback: String): String {
        return try {
            val obj = JSONObject(body)
            obj.optString("detail").ifBlank { obj.optString("message").ifBlank { fallback } }
        } catch (_: Exception) {
            fallback
        }
    }

    private fun tryPostPathLan(lanUrl: String, path: String, payload: JSONObject): Z1ActionResult {
        return try {
            val (code, body) = postJson(
                fullUrl = "$lanUrl$path",
                payload = payload,
                connectTimeoutMs = 1500,
                readTimeoutMs = 2500,
            )
            if (code in 200..299) {
                Z1ActionResult(ok = true, message = "OK", httpCode = code)
            } else {
                Z1ActionResult(
                    ok = false,
                    message = extractErrorDetail(body, "LAN HTTP $code"),
                    httpCode = code,
                )
            }
        } catch (exc: Exception) {
            Z1ActionResult(ok = false, message = exc.message ?: exc.javaClass.simpleName, httpCode = 0)
        }
    }

    private fun tryPostPathRemote(
        context: Context,
        remoteUrl: String,
        pinnedFp: String,
        path: String,
        payload: JSONObject,
    ): Z1ActionResult {
        if (remoteUrl.isEmpty() || pinnedFp.length != 64) {
            return Z1ActionResult(ok = false, message = "Remote not paired", httpCode = 0)
        }
        return try {
            var token = Z1Prefs.getValidToken(context)
            if (token.isEmpty()) {
                token = authenticateRemote(context, remoteUrl, pinnedFp).orEmpty()
            }
            if (token.isEmpty()) {
                return Z1ActionResult(ok = false, message = "Remote auth failed", httpCode = 401)
            }
            var (code, body) = postJson(
                fullUrl = "$remoteUrl$path",
                payload = payload,
                pinnedFp = pinnedFp,
                bearerToken = token,
                connectTimeoutMs = 3000,
                readTimeoutMs = 3500,
            )
            if (code == 401) {
                Z1Prefs.clearToken(context)
                token = authenticateRemote(context, remoteUrl, pinnedFp).orEmpty()
                if (token.isEmpty()) {
                    return Z1ActionResult(ok = false, message = "Remote key rejected/revoked", httpCode = 401)
                }
                val retry = postJson(
                    fullUrl = "$remoteUrl$path",
                    payload = payload,
                    pinnedFp = pinnedFp,
                    bearerToken = token,
                    connectTimeoutMs = 3000,
                    readTimeoutMs = 3500,
                )
                code = retry.first
                body = retry.second
            }
            if (code in 200..299) {
                Z1ActionResult(ok = true, message = "OK", httpCode = code)
            } else {
                Z1ActionResult(
                    ok = false,
                    message = extractErrorDetail(body, "Remote HTTP $code"),
                    httpCode = code,
                )
            }
        } catch (exc: Exception) {
            Z1ActionResult(ok = false, message = "Remote: ${exc.message ?: exc.javaClass.simpleName}", httpCode = 0)
        }
    }

    private fun postPathWithRouting(context: Context, path: String, payload: JSONObject): Z1ActionResult {
        val lanUrl = Z1Prefs.getServerUrl(context)
        val remoteUrl = Z1Prefs.getRemoteUrl(context)
        val pinnedFp = Z1Prefs.getPinnedFingerprint(context)
        val activeEndpoint = Z1Prefs.getActiveEndpoint(context)
        val onWifi = isOnWifi(context)
        val hasVpn = hasVpnTransport(context)
        val nowMs = System.currentTimeMillis()
        val plan = buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = pinnedFp,
            activeEndpoint = activeEndpoint,
            onWifi = onWifi,
            hasVpn = hasVpn,
            nowMs = nowMs,
            lastLanProbeMs = Z1Prefs.getLastLanProbeAtMs(context),
            lastSeenOnWifi = Z1Prefs.getLastSeenOnWifi(context),
            preferLanProbe = false,
        )

        val primaryRes = if (plan.primaryMode == Z1Prefs.ENDPOINT_REMOTE) {
            tryPostPathRemote(context, remoteUrl, pinnedFp, path, payload)
        } else {
            tryPostPathLan(lanUrl, path, payload)
        }
        // Only fall back on transport failure (httpCode == 0), never duplicate an HTTP 409/400 command
        if (primaryRes.ok || primaryRes.httpCode != 0) {
            return primaryRes
        }
        if (plan.fallbackMode != null) {
            return if (plan.fallbackMode == Z1Prefs.ENDPOINT_REMOTE) {
                tryPostPathRemote(context, remoteUrl, pinnedFp, path, payload)
            } else {
                tryPostPathLan(lanUrl, path, payload)
            }
        }
        return primaryRes
    }

    fun sendMachineAction(context: Context, payload: JSONObject): Z1ActionResult {
        return postPathWithRouting(context, "/api/monitor/machine-action", payload)
    }

    fun setScheduledPause(context: Context, segmentIndex: Int): Z1ActionResult {
        return postPathWithRouting(
            context,
            "/api/monitor/scheduled-pause",
            JSONObject().put("segment_index", segmentIndex),
        )
    }

    fun togglePauseAfterCurrent(context: Context): Z1ActionResult {
        return postPathWithRouting(
            context,
            "/api/monitor/scheduled-pause",
            JSONObject().put("action", "toggle_current"),
        )
    }

    fun openEventsStream(context: Context): OpenedEventsStream? {
        val lanUrl = Z1Prefs.getServerUrl(context)
        val remoteUrl = Z1Prefs.getRemoteUrl(context)
        val pinnedFp = Z1Prefs.getPinnedFingerprint(context)
        val activeEndpoint = Z1Prefs.getActiveEndpoint(context)
        val onWifi = isOnWifi(context)
        val hasVpn = hasVpnTransport(context)
        val nowMs = System.currentTimeMillis()
        val plan = buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = pinnedFp,
            activeEndpoint = activeEndpoint,
            onWifi = onWifi,
            hasVpn = hasVpn,
            nowMs = nowMs,
            lastLanProbeMs = Z1Prefs.getLastLanProbeAtMs(context),
            lastSeenOnWifi = Z1Prefs.getLastSeenOnWifi(context),
            preferLanProbe = false,
        )

        fun tryOpen(mode: String, baseUrl: String): OpenedEventsStream? {
            if (baseUrl.isBlank()) return null
            return try {
                val viaRemote = (mode == Z1Prefs.ENDPOINT_REMOTE)
                val token = if (viaRemote) {
                    if (pinnedFp.length != 64) return null
                    var tok = Z1Prefs.getValidToken(context)
                    if (tok.isEmpty()) {
                        tok = authenticateRemote(context, baseUrl, pinnedFp).orEmpty()
                    }
                    if (tok.isEmpty()) return null
                    tok
                } else {
                    null
                }
                val conn = openConnection(
                    fullUrl = "$baseUrl/api/monitor/events",
                    method = "GET",
                    pinnedFp = if (viaRemote) pinnedFp else null,
                    bearerToken = token,
                    connectTimeoutMs = if (viaRemote) 3500 else 1800,
                    readTimeoutMs = 25_000,
                )
                conn.setRequestProperty("Accept", "text/event-stream")
                OpenedEventsStream(conn = conn, viaRemote = viaRemote, sourceEndpoint = baseUrl)
            } catch (_: Exception) {
                null
            }
        }

        return tryOpen(plan.primaryMode, plan.primaryUrl)
            ?: if (plan.fallbackMode != null && plan.fallbackUrl != null) {
                tryOpen(plan.fallbackMode, plan.fallbackUrl)
            } else {
                null
            }
    }

    fun cancelActiveUpload(context: Context): Z1ActionResult {
        return postPathWithRouting(context, "/api/z1/jobs/cancel", JSONObject())
    }

    fun listPairedKeys(lanBaseUrl: String): List<PairedKeyEntry>? {
        var conn: HttpURLConnection? = null
        return try {
            conn = openConnection("$lanBaseUrl/api/monitor/auth/keys", "GET", connectTimeoutMs = 1800, readTimeoutMs = 2500)
            if (conn.responseCode !in 200..299) return null
            val obj = JSONObject(readBody(conn))
            val arr = obj.optJSONArray("keys") ?: JSONArray()
            val out = mutableListOf<PairedKeyEntry>()
            for (i in 0 until arr.length()) {
                val item = arr.optJSONObject(i) ?: continue
                out.add(
                    PairedKeyEntry(
                        keyId = item.optString("key_id", ""),
                        label = item.optString("label", "Device"),
                        lastUsedAt = item.optString("last_used_at", ""),
                    )
                )
            }
            out
        } catch (_: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    fun revokePairedKey(lanBaseUrl: String, keyId: String): Boolean {
        var conn: HttpURLConnection? = null
        return try {
            conn = openConnection("$lanBaseUrl/api/monitor/auth/keys/$keyId", "DELETE", connectTimeoutMs = 1800, readTimeoutMs = 2500)
            conn.responseCode in 200..299
        } catch (_: Exception) {
            false
        } finally {
            conn?.disconnect()
        }
    }

    private fun tryOpenCameraStreamLan(
        lanUrl: String,
        enhance: Boolean,
        zoom2x: Boolean,
        connectTimeoutMs: Int,
        readTimeoutMs: Int,
    ): Pair<HttpURLConnection?, String?> {
        val fullUrl = Z1CameraStream.buildStreamUrl(
            baseUrl = lanUrl,
            enhance = enhance,
            zoom2x = zoom2x,
        )
        var conn: HttpURLConnection? = null
        return try {
            conn = openConnection(
                fullUrl = fullUrl,
                method = "GET",
                connectTimeoutMs = connectTimeoutMs,
                readTimeoutMs = readTimeoutMs,
            )
            val code = conn.responseCode
            if (code in 200..299) {
                conn to null
            } else {
                conn.disconnect()
                null to "LAN HTTP $code"
            }
        } catch (exc: Exception) {
            conn?.disconnect()
            null to (exc.message ?: exc.javaClass.simpleName)
        }
    }

    private fun tryOpenCameraStreamRemote(
        context: Context,
        remoteUrl: String,
        pinnedFp: String,
        enhance: Boolean,
        zoom2x: Boolean,
        connectTimeoutMs: Int,
        readTimeoutMs: Int,
    ): Pair<HttpURLConnection?, String?> {
        if (remoteUrl.isEmpty() || pinnedFp.length != 64) {
            return null to "Remote not paired"
        }
        val fullUrl = Z1CameraStream.buildStreamUrl(
            baseUrl = remoteUrl,
            enhance = enhance,
            zoom2x = zoom2x,
        )
        var conn: HttpURLConnection? = null
        return try {
            var token = Z1Prefs.getValidToken(context)
            if (token.isEmpty()) {
                token = authenticateRemote(context, remoteUrl, pinnedFp).orEmpty()
            }
            if (token.isEmpty()) {
                return null to "Remote auth failed"
            }
            conn = openConnection(
                fullUrl = fullUrl,
                method = "GET",
                pinnedFp = pinnedFp,
                bearerToken = token,
                connectTimeoutMs = connectTimeoutMs,
                readTimeoutMs = readTimeoutMs,
            )
            var code = conn.responseCode
            if (code == 401) {
                conn.disconnect()
                conn = null
                Z1Prefs.clearToken(context)
                token = authenticateRemote(context, remoteUrl, pinnedFp).orEmpty()
                if (token.isEmpty()) {
                    return null to "Remote key rejected"
                }
                conn = openConnection(
                    fullUrl = fullUrl,
                    method = "GET",
                    pinnedFp = pinnedFp,
                    bearerToken = token,
                    connectTimeoutMs = connectTimeoutMs,
                    readTimeoutMs = readTimeoutMs,
                )
                code = conn.responseCode
            }
            if (code in 200..299) {
                conn to null
            } else {
                conn.disconnect()
                null to "Remote HTTP $code"
            }
        } catch (exc: Exception) {
            conn?.disconnect()
            null to "Remote: ${exc.message ?: exc.javaClass.simpleName}"
        }
    }

    fun openCameraStreamConnection(
        context: Context,
        enhance: Boolean,
        zoom2x: Boolean,
        connectTimeoutMs: Int = 3500,
        readTimeoutMs: Int = 8000,
    ): Pair<HttpURLConnection?, String?> {
        val lanUrl = Z1Prefs.getServerUrl(context)
        val remoteUrl = Z1Prefs.getRemoteUrl(context)
        val pinnedFp = Z1Prefs.getPinnedFingerprint(context)
        val activeEndpoint = Z1Prefs.getActiveEndpoint(context)
        val onWifi = isOnWifi(context)
        val hasVpn = hasVpnTransport(context)
        val nowMs = System.currentTimeMillis()
        val plan = buildEndpointPlan(
            lanUrl = lanUrl,
            remoteUrl = remoteUrl,
            pinnedFp = pinnedFp,
            activeEndpoint = activeEndpoint,
            onWifi = onWifi,
            hasVpn = hasVpn,
            nowMs = nowMs,
            lastLanProbeMs = Z1Prefs.getLastLanProbeAtMs(context),
            lastSeenOnWifi = Z1Prefs.getLastSeenOnWifi(context),
            preferLanProbe = false,
        )

        val (primaryConn, primaryErr) = if (plan.primaryMode == Z1Prefs.ENDPOINT_REMOTE) {
            tryOpenCameraStreamRemote(
                context = context,
                remoteUrl = remoteUrl,
                pinnedFp = pinnedFp,
                enhance = enhance,
                zoom2x = zoom2x,
                connectTimeoutMs = connectTimeoutMs,
                readTimeoutMs = readTimeoutMs,
            )
        } else {
            tryOpenCameraStreamLan(
                lanUrl = lanUrl,
                enhance = enhance,
                zoom2x = zoom2x,
                connectTimeoutMs = if (plan.isLanRecoveryProbe) 1200 else connectTimeoutMs,
                readTimeoutMs = readTimeoutMs,
            )
        }
        if (primaryConn != null) {
            return primaryConn to null
        }

        if (plan.fallbackMode != null) {
            val (fallbackConn, fallbackErr) = if (plan.fallbackMode == Z1Prefs.ENDPOINT_REMOTE) {
                tryOpenCameraStreamRemote(
                    context = context,
                    remoteUrl = remoteUrl,
                    pinnedFp = pinnedFp,
                    enhance = enhance,
                    zoom2x = zoom2x,
                    connectTimeoutMs = connectTimeoutMs,
                    readTimeoutMs = readTimeoutMs,
                )
            } else {
                tryOpenCameraStreamLan(
                    lanUrl = lanUrl,
                    enhance = enhance,
                    zoom2x = zoom2x,
                    connectTimeoutMs = connectTimeoutMs,
                    readTimeoutMs = readTimeoutMs,
                )
            }
            if (fallbackConn != null) {
                return fallbackConn to null
            }
            return null to (fallbackErr ?: primaryErr ?: "Camera stream unavailable")
        }

        return null to (primaryErr ?: "Camera stream unavailable")
    }

    fun offlineSnapshot(
        error: String?,
        viaRemote: Boolean = false,
        sourceEndpoint: String = "",
    ): Z1SummarySnapshot = Z1SummarySnapshot(
        reachable = false,
        connected = false,
        state = "Offline",
        pct = 0,
        job = "",
        remSec = 0,
        tcWait = false,
        tcHas = false,
        tcEtaSec = 0,
        tcTool = 0,
        viaRemote = viaRemote,
        error = error,
        sourceEndpoint = sourceEndpoint,
    )

    fun isNetworkConnected(context: Context): Boolean {
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return true
        val net = cm.activeNetwork ?: return false
        val caps = cm.getNetworkCapabilities(net) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
    }

    fun isOnWifi(context: Context): Boolean {
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return true
        val net = cm.activeNetwork ?: return false
        val caps = cm.getNetworkCapabilities(net) ?: return false
        return caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
    }

    fun hasVpnTransport(context: Context): Boolean {
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return false
        val net = cm.activeNetwork ?: return false
        val caps = cm.getNetworkCapabilities(net) ?: return false
        return caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)
    }

    fun stripUrlScheme(rawUrl: String): String {
        return rawUrl.trim()
            .removePrefix("https://")
            .removePrefix("HTTPS://")
            .removePrefix("http://")
            .removePrefix("HTTP://")
            .trimEnd('/')
    }

    fun formatCompactAge(ageSec: Int): String {
        val s = ageSec.coerceAtLeast(0)
        return when {
            s < 60 -> "<1m"
            s < 3600 -> "${s / 60}m"
            s < 86400 -> {
                val h = s / 3600
                val m = (s % 3600) / 60
                if (m > 0 && h < 6) "${h}h${m}m" else "${h}h"
            }
            else -> "${s / 86400}d"
        }
    }

    fun computeLiveItemEtaSec(baseSec: Int, isActive: Boolean, liveDeltaSec: Int): Int {
        val clampedBase = baseSec.coerceAtLeast(0)
        if (!isActive || liveDeltaSec <= 0) return clampedBase
        return (clampedBase - liveDeltaSec).coerceAtLeast(0)
    }

    fun parseColonDurationSec(raw: String): Int? {
        val parts = raw.trim().split(":")
        return when (parts.size) {
            2 -> {
                val m = parts[0].toIntOrNull() ?: return null
                val s = parts[1].toIntOrNull() ?: return null
                (m * 60 + s).coerceAtLeast(0)
            }
            3 -> {
                val h = parts[0].toIntOrNull() ?: return null
                val m = parts[1].toIntOrNull() ?: return null
                val s = parts[2].toIntOrNull() ?: return null
                (h * 3600 + m * 60 + s).coerceAtLeast(0)
            }
            else -> null
        }
    }

    fun formatDuration(totalSec: Int, format: String = Z1Prefs.FMT_HMS_LETTERS): String {
        val s = totalSec.coerceAtLeast(0)
        val hours = s / 3600
        val mins = (s % 3600) / 60
        val secs = s % 60
        return when (format) {
            Z1Prefs.FMT_COLON -> if (hours > 0) {
                String.format(Locale.US, "%d:%02d:%02d", hours, mins, secs)
            } else {
                String.format(Locale.US, "%02d:%02d", mins, secs)
            }
            Z1Prefs.FMT_HM_COMPACT -> when {
                hours > 0 -> String.format(Locale.US, "%dh%02dm", hours, mins)
                mins > 0 -> String.format(Locale.US, "%dm", mins)
                else -> String.format(Locale.US, "%ds", secs)
            }
            else -> when {
                hours > 0 -> String.format(Locale.US, "%dh%02dm%02ds", hours, mins, secs)
                mins > 0 -> String.format(Locale.US, "%dm%02ds", mins, secs)
                else -> String.format(Locale.US, "%ds", secs)
            }
        }
    }

    fun formatWallClockAt(targetEpochMs: Long, use24h: Boolean): String {
        val pattern = if (use24h) "HH:mm" else "h:mm a"
        return SimpleDateFormat(pattern, Locale.getDefault()).format(Date(targetEpochMs))
    }

    fun formatWallClockOffset(offsetSec: Int, use24h: Boolean): String {
        val targetMs = System.currentTimeMillis() + offsetSec.coerceAtLeast(0) * 1000L
        return formatWallClockAt(targetMs, use24h)
    }

    fun formatBytesCompact(bytes: Long): String {
        val b = bytes.coerceAtLeast(0L)
        return when {
            b >= 1_048_576L -> String.format(Locale.US, "%.2f MB", b.toDouble() / 1_048_576.0)
            b >= 1_024L -> String.format(Locale.US, "%.0f KB", b.toDouble() / 1_024.0)
            else -> "$b B"
        }
    }

    fun formatTransferBytes(doneBytes: Long, totalBytes: Long): String {
        if (totalBytes <= 0L) {
            return if (doneBytes > 0L) formatBytesCompact(doneBytes) else ""
        }
        return if (totalBytes >= 1_048_576L) {
            String.format(
                Locale.US,
                "%.2f / %.2f MB",
                doneBytes.coerceAtLeast(0L).toDouble() / 1_048_576.0,
                totalBytes.toDouble() / 1_048_576.0,
            )
        } else {
            "${formatBytesCompact(doneBytes)} / ${formatBytesCompact(totalBytes)}"
        }
    }
}
