package io.github.nanomuse.community

import android.content.Context
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.content.pm.Signature
import android.os.Build
import com.openminis.app.BuildConfig
import com.openminis.app.data.PendingUpdateStore
import com.openminis.app.data.UpdateChecker
import com.openminis.app.logging.AppLogger
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * The installed version and the latest one, side by side (shared contract C2). The latest
 * comes from the download index on nanomuse.cn first, then GitHub's latest release; it is
 * looked up at most once a day and the answer kept, with a "check now" for a stale or failed
 * check. On Android, tapping Update downloads the ABI-matched APK directly in-app from
 * nanomuse.cn/dl/ (falling back to GitHub), verifies its SHA-256 sidecar, and hands it to
 * Android's package installer via FileProvider without sending the user to a 16-file web page.
 */
object UpdateCheck {
    private const val TAG = "UpdateCheck"
    private const val PREFS = "nm.update"
    private const val KEY_LATEST = "latest"
    private const val KEY_CHECKED_AT = "checked_at"
    private const val KEY_FAILED = "failed"
    private const val KEY_APK_URL = "apk_url"
    private const val KEY_APK_FALLBACK_URL = "apk_fallback_url"
    private const val KEY_SHA_URL = "sha_url"
    private const val KEY_APK_SIZE = "apk_size"

    /** Fallback web download page when no direct APK asset is matched or download fails. */
    const val DOWNLOAD_URL = "https://nanomuse.cn/dl/"
    const val INDEX_URL = "https://nanomuse.cn/dl/index.json"
    const val GITHUB_LATEST_URL = "https://api.github.com/repos/nano-muse/nanoMuse/releases/latest"
    private const val GITHUB_DOWNLOAD_BASE = "https://github.com/nano-muse/nanoMuse/releases/download"

    /** A check is repeated at most this often on its own. */
    const val FRESH_MS = 24L * 60 * 60 * 1000

    data class ReleaseAsset(
        val version: String,
        val apkUrl: String? = null,
        val fallbackApkUrl: String? = null,
        val sha256Url: String? = null,
        val apkSize: Long = 0L,
    )

    data class State(
        /** The newest release known, without the `v` (null = never found out). */
        val latest: String? = null,
        /** When the last check ran, epoch ms (0 = never). */
        val checkedAt: Long = 0L,
        /** The last check could not reach either source. */
        val failed: Boolean = false,
        val checking: Boolean = false,
        /** Direct mirror URL for this device's ABI APK (nullable on legacy cache). */
        val apkUrl: String? = null,
        val fallbackApkUrl: String? = null,
        val sha256Url: String? = null,
        val apkSize: Long = 0L,
        val downloading: Boolean = false,
        val verifying: Boolean = false,
        /** 0..1 when Content-Length is known, -1f when indeterminate. */
        val downloadProgress: Float = 0f,
        val readyApkPath: String? = null,
        val downloadError: String? = null,
    ) {
        /** The latest is newer than this build. */
        val newer: Boolean get() = latest != null && isNewer(latest, BuildConfig.VERSION_NAME)
        val hasDirectApk: Boolean get() = !apkUrl.isNullOrBlank() || !fallbackApkUrl.isNullOrBlank()
    }

    private val _state = MutableStateFlow<State?>(null)

    /** The state as the screens follow it; [load] fills it from the prefs first. */
    val state: StateFlow<State?> = _state.asStateFlow()

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val busy = AtomicBoolean(false)
    private val http: OkHttpClient by lazy {
        OkHttpClient.Builder().connectTimeout(6, TimeUnit.SECONDS).readTimeout(8, TimeUnit.SECONDS).build()
    }

    private fun prefs(context: Context) = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /** "0.1.35 (36)" — the build the person has. */
    fun installed(): String = "${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE})"

    /** The kept state, read from prefs the first time. */
    fun load(context: Context): State {
        _state.value?.let { return it }
        val p = prefs(context)
        val pendingFile = pendingFor(context, p.getString(KEY_LATEST, null))
        val s = State(
            latest = p.getString(KEY_LATEST, null),
            checkedAt = p.getLong(KEY_CHECKED_AT, 0L),
            failed = p.getBoolean(KEY_FAILED, false),
            apkUrl = p.getString(KEY_APK_URL, null),
            fallbackApkUrl = p.getString(KEY_APK_FALLBACK_URL, null),
            sha256Url = p.getString(KEY_SHA_URL, null),
            apkSize = p.getLong(KEY_APK_SIZE, 0L),
            readyApkPath = pendingFile?.absolutePath,
        )
        _state.value = s
        return s
    }

    /** A check when the last one is older than a day, or did not get through and is older than an hour. */
    fun refreshIfStale(context: Context) {
        val s = load(context)
        val age = System.currentTimeMillis() - s.checkedAt
        if (age < if (s.failed) RETRY_MS else FRESH_MS) return
        checkNow(context)
    }

    private const val RETRY_MS = 60L * 60 * 1000

    /** A check right now (the row's tap). */
    fun checkNow(context: Context) {
        if (!busy.compareAndSet(false, true)) return
        val app = context.applicationContext
        val current = load(app)
        _state.value = current.copy(checking = true, downloadError = null)
        scope.launch {
            try {
                val rel = fetchLatestRelease()
                val now = System.currentTimeMillis()
                val p = prefs(app)
                val kept = p.getString(KEY_LATEST, null)
                val nextLatest = rel?.version ?: kept
                p.edit()
                    .putString(KEY_LATEST, nextLatest)
                    .putLong(KEY_CHECKED_AT, now)
                    .putBoolean(KEY_FAILED, rel == null)
                    .putString(KEY_APK_URL, if (rel == null) current.apkUrl else rel.apkUrl)
                    .putString(KEY_APK_FALLBACK_URL, if (rel == null) current.fallbackApkUrl else rel.fallbackApkUrl)
                    .putString(KEY_SHA_URL, if (rel == null) current.sha256Url else rel.sha256Url)
                    .putLong(KEY_APK_SIZE, rel?.apkSize ?: p.getLong(KEY_APK_SIZE, 0L))
                    .apply()
                val pending = pendingFor(app, nextLatest)
                _state.value = (_state.value ?: current).copy(
                    latest = nextLatest,
                    checkedAt = now,
                    failed = rel == null,
                    checking = false,
                    apkUrl = if (rel == null) current.apkUrl else rel.apkUrl,
                    fallbackApkUrl = if (rel == null) current.fallbackApkUrl else rel.fallbackApkUrl,
                    sha256Url = if (rel == null) current.sha256Url else rel.sha256Url,
                    apkSize = rel?.apkSize ?: current.apkSize,
                    readyApkPath = pending?.absolutePath,
                )
            } finally {
                busy.set(false)
            }
        }
    }

    // Metadata only on the UI thread. Neither a cached path nor its own hash proves
    // that a previous download is the package currently advertised by the publisher.
    private fun pendingFor(context: Context, target: String?): File? {
        val pending = PendingUpdateStore.getPending(context) ?: return null
        return File(pending.apkPath).takeIf {
            target != null && isNewer(target, BuildConfig.VERSION_NAME) &&
                target == pending.targetVersionName && it.isFile && pending.sha256 != null
        }
    }

    internal fun expectedDigest(asset: ReleaseAsset, read: (String) -> String?): String? {
        val urls = listOfNotNull(asset.apkUrl, asset.fallbackApkUrl).distinct()
        val name = "nanoMuse-${asset.version}-arm64.apk"
        if (urls.isEmpty() || urls.any { it.substringAfterLast('/') != name }) return null
        val sidecars = urls.map { "$it.sha256" }
        if (asset.sha256Url == null || asset.sha256Url !in sidecars) return null
        for (url in sidecars) {
            val line = read(url)?.trim() ?: continue
            val digest = parseSha256Text(line) ?: continue
            val file = line.drop(digest.length).trim().removePrefix("*")
            if (file.isEmpty() || file == name) return digest
        }
        return null
    }

    internal fun matchesRelease(file: File, asset: ReleaseAsset, digest: String): Boolean =
        file.isFile && file.length() > 0 && (asset.apkSize <= 0 || asset.apkSize == file.length()) &&
            runCatching { PendingUpdateStore.sha256(file).equals(digest, ignoreCase = true) }.getOrDefault(false)

    @Suppress("DEPRECATION")
    private fun signingFlags(): Int =
        if (Build.VERSION.SDK_INT >= 28) PackageManager.GET_SIGNING_CERTIFICATES else PackageManager.GET_SIGNATURES

    @Suppress("DEPRECATION")
    private fun PackageInfo.currentSigners(): Set<Signature> =
        if (Build.VERSION.SDK_INT >= 28) signingInfo?.apkContentsSigners?.toSet().orEmpty()
        else signatures?.toSet().orEmpty()

    @Suppress("DEPRECATION")
    private fun PackageInfo.code(): Long = if (Build.VERSION.SDK_INT >= 28) longVersionCode else versionCode.toLong()

    fun signingFingerprint(context: Context): String? = runCatching {
        val info = context.packageManager.getPackageInfo(context.packageName, signingFlags())
        val signer = info.currentSigners().singleOrNull() ?: return null
        MessageDigest.getInstance("SHA-256").digest(signer.toByteArray()).joinToString("") { "%02x".format(it) }
    }.getOrNull()

    private fun compatible(app: Context, file: File, version: String): Boolean {
        val pm = app.packageManager
        val installed = pm.getPackageInfo(app.packageName, signingFlags())
        val apk = pm.getPackageArchiveInfo(file.absolutePath, signingFlags()) ?: return false
        val signers = installed.currentSigners()
        return apk.packageName == app.packageName && apk.versionName == version &&
            apk.code() > installed.code() && signers.isNotEmpty() && signers == apk.currentSigners()
    }

    /** One verification path for fresh downloads and resumes after the install permission screen. */
    fun downloadAndInstall(context: Context) {
        val app = context.applicationContext
        val current = load(app)
        if (!current.newer || !busy.compareAndSet(false, true)) return
        _state.value = current.copy(verifying = true, downloadError = null, readyApkPath = null)
        scope.launch {
            try {
                val asset = fetchLatestRelease() ?: error("Release unavailable")
                check(asset.version == current.latest) { "Release changed, refresh required" }
                val digest = expectedDigest(asset, ::get) ?: error("Release checksum unavailable")
                var file = pendingFor(app, asset.version)?.takeIf { matchesRelease(it, asset, digest) }
                if (file == null) {
                    PendingUpdateStore.clearPending(app)
                    for (url in listOfNotNull(asset.apkUrl, asset.fallbackApkUrl).distinct()) {
                        _state.value = current.copy(downloading = true, readyApkPath = null, downloadProgress = 0f)
                        // Passing no version keeps the upstream downloader from making an
                        // unverified package resumable before this check finishes.
                        val result = UpdateChecker.download(app, url) { progress ->
                            _state.value = _state.value?.copy(downloadProgress = progress.coerceIn(0f, 1f))
                        }
                        if (result !is UpdateChecker.DownloadResult.Success) continue
                        _state.value = current.copy(verifying = true, readyApkPath = null)
                        if (matchesRelease(result.file, asset, digest)) {
                            file = result.file
                            break
                        }
                        result.file.delete()
                    }
                }
                val verified = file ?: error("No verified APK")
                if (!compatible(app, verified, asset.version)) {
                    PendingUpdateStore.clearPending(app)
                    error("Incompatible APK")
                }
                PendingUpdateStore.setPending(app, PendingUpdateStore.PendingUpdate(
                    asset.version, verified.absolutePath, verified.length(), digest, System.currentTimeMillis(),
                ))
                withContext(Dispatchers.Main) {
                    if (!UpdateChecker.canInstall(app)) {
                        _state.value = current.copy(readyApkPath = verified.absolutePath)
                        UpdateChecker.openInstallPermissionSettings(app)
                    } else {
                        check(UpdateChecker.installApk(app, verified)) { "Installer unavailable" }
                        _state.value = current.copy(readyApkPath = null)
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                prefs(app).edit().putLong(KEY_CHECKED_AT, 0L).apply()
                AppLogger.warning(TAG, "Update stopped: ${e.javaClass.simpleName}")
                _state.value = current.copy(readyApkPath = null, downloadError = "update_failed", checkedAt = 0L)
            } finally {
                busy.set(false)
            }
        }
    }

    /** The index on nanomuse.cn, then GitHub; null when neither answered with a version. */
    internal fun fetchLatest(): String? = fetchLatestRelease()?.version

    internal fun fetchLatestRelease(): ReleaseAsset? {
        get(INDEX_URL)?.let { parseIndexRelease(it) }?.let { return it }
        return get(GITHUB_LATEST_URL)?.let { parseGitHubLatestRelease(it) }
    }

    private fun get(url: String): String? = try {
        val req = Request.Builder().url(url).get()
            .header("User-Agent", "nanoMuse-Android/${BuildConfig.VERSION_NAME}")
            .header("Accept", "application/json, text/plain;q=0.9, */*;q=0.5")
            .build()
        http.newCall(req).execute().use { r ->
            if (r.isSuccessful) {
                r.body?.string()
            } else {
                AppLogger.info(TAG, "GET $url → HTTP ${r.code}")
                null
            }
        }
    } catch (e: Exception) {
        AppLogger.info(TAG, "GET $url failed: ${e.javaClass.simpleName}")
        null
    }

    /** `{"releases":[{"tag":"v0.1.34",…},…]}`, newest first → "0.1.34". */
    fun parseIndex(text: String): String? = parseIndexRelease(text)?.version

    /** Parse newest release tag + ABI-matched mirror APK & SHA-256 URLs from nanomuse.cn/dl/index.json. */
    fun parseIndexRelease(
        text: String,
        supportedAbis: List<String> = runCatching { Build.SUPPORTED_ABIS?.toList() }.getOrNull().orEmpty(),
    ): ReleaseAsset? {
        val o = runCatching { JSONObject(text) }.getOrNull() ?: return null
        val releases = o.optJSONArray("releases") ?: return null
        for (i in 0 until releases.length()) {
            val rel = releases.optJSONObject(i) ?: continue
            val rawTag = rel.optString("tag").trim()
            val version = normalize(rawTag)
            if (version.isEmpty()) continue
            val assets = rel.optJSONArray("assets")
            val picked = pickApkAssetName(assets, supportedAbis)
            val apkName = picked?.first
            val apkSize = picked?.second ?: 0L
            val shaName = apkName?.let { findAssetName(assets, "$it.sha256") }
            return ReleaseAsset(
                version = version,
                apkUrl = apkName?.let { "${DOWNLOAD_URL}$rawTag/$it" },
                fallbackApkUrl = apkName?.let { "$GITHUB_DOWNLOAD_BASE/$rawTag/$it" },
                sha256Url = shaName?.let { "${DOWNLOAD_URL}$rawTag/$it" },
                apkSize = apkSize,
            )
        }
        return null
    }

    /** GitHub's `/releases/latest` → its `tag_name`, normalised. */
    fun parseGitHubLatest(text: String): String? = parseGitHubLatestRelease(text)?.version

    fun parseGitHubLatestRelease(
        text: String,
        supportedAbis: List<String> = runCatching { Build.SUPPORTED_ABIS?.toList() }.getOrNull().orEmpty(),
    ): ReleaseAsset? {
        val o = runCatching { JSONObject(text) }.getOrNull() ?: return null
        val rawTag = o.optString("tag_name").trim()
        val version = normalize(rawTag)
        if (version.isEmpty()) return null
        val assets = o.optJSONArray("assets")
        val picked = pickApkAssetName(assets, supportedAbis)
        val apkName = picked?.first
        val apkSize = picked?.second ?: 0L
        var directUrl: String? = null
        var shaUrl: String? = null
        if (assets != null && apkName != null) {
            for (i in 0 until assets.length()) {
                val a = assets.optJSONObject(i) ?: continue
                val n = a.optString("name")
                val u = a.optString("browser_download_url").ifEmpty { null }
                if (n == apkName) directUrl = u
                if (n == "$apkName.sha256") shaUrl = u
            }
        }
        return ReleaseAsset(
            version = version,
            apkUrl = directUrl,
            fallbackApkUrl = apkName?.let { "${DOWNLOAD_URL}$rawTag/$it" },
            sha256Url = shaUrl,
            apkSize = apkSize,
        )
    }

    /** Choose the best matching `.apk` asset for [supportedAbis] (prefers arm64 on arm64 devices, never debug APKs). */
    fun pickApkAssetName(assets: JSONArray?, supportedAbis: List<String>): Pair<String, Long>? {
        if (assets == null) return null
        val apks = mutableListOf<Pair<String, Long>>()
        for (i in 0 until assets.length()) {
            val a = assets.optJSONObject(i) ?: continue
            val name = a.optString("name").trim()
            val low = name.lowercase()
            if (low.endsWith(".apk") && !low.contains("debug")) {
                apks += name to a.optLong("size", 0L)
            }
        }
        if (apks.isEmpty()) return null
        val wantsArm64 = supportedAbis.any { it.contains("arm64", ignoreCase = true) }
        val wantsArm32 = supportedAbis.any { it.startsWith("armeabi", ignoreCase = true) }
        val wantsX64 = supportedAbis.any { it.equals("x86_64", ignoreCase = true) }
        if (wantsArm64) {
            apks.firstOrNull { it.first.contains("arm64", ignoreCase = true) }?.let { return it }
        }
        if (wantsX64) {
            apks.firstOrNull { it.first.contains("x86_64", ignoreCase = true) || it.first.contains("x64", ignoreCase = true) }?.let { return it }
        }
        if (wantsArm32) {
            apks.firstOrNull { it.first.contains("armeabi", ignoreCase = true) || it.first.contains("armv7", ignoreCase = true) }?.let { return it }
        }
        apks.firstOrNull { it.first.contains("universal", ignoreCase = true) }?.let { return it }
        return if (supportedAbis.isEmpty()) apks.first() else null
    }

    private fun findAssetName(assets: JSONArray?, exact: String): String? {
        if (assets == null) return null
        for (i in 0 until assets.length()) {
            val n = assets.optJSONObject(i)?.optString("name")?.trim() ?: continue
            if (n == exact) return n
        }
        return null
    }

    /** Parse `sha256sum` output (`"<64 hex>  filename"`). */
    fun parseSha256Text(text: String): String? {
        val token = text.trim().split(Regex("\\s+")).firstOrNull().orEmpty()
        return token.takeIf { it.length == 64 && it.all { c -> c in '0'..'9' || c in 'a'..'f' || c in 'A'..'F' } }
    }

    /** "v0.1.35" → "0.1.35"; a stray space or newline goes. */
    fun normalize(tag: String): String = tag.trim().removePrefix("v").removePrefix("V").trim()

    /**
     * Semver-ish: numeric parts compared as numbers, a missing part is 0, and a pre-release
     * label ("0.1.35-rc1") sorts below the plain version it precedes.
     */
    fun compare(a: String, b: String): Int {
        fun split(v: String): Pair<List<Int>, String> {
            val core = v.substringBefore('-')
            val label = v.substringAfter('-', "")
            return core.split('.').map { it.filter(Char::isDigit).toIntOrNull() ?: 0 } to label
        }
        val (an, al) = split(normalize(a))
        val (bn, bl) = split(normalize(b))
        for (i in 0 until maxOf(an.size, bn.size)) {
            val c = (an.getOrNull(i) ?: 0).compareTo(bn.getOrNull(i) ?: 0)
            if (c != 0) return c
        }
        return when {
            al == bl -> 0
            al.isEmpty() -> 1
            bl.isEmpty() -> -1
            else -> al.compareTo(bl)
        }
    }

    fun isNewer(latest: String, installed: String): Boolean = compare(latest, installed) > 0
}
