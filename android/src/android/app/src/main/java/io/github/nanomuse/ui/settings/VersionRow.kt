package io.github.nanomuse.ui.settings

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.widget.Toast
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.SystemUpdate
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.openminis.app.BuildConfig
import com.openminis.app.R
import androidx.compose.runtime.produceState
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import io.github.nanomuse.community.UpdateCheck
import io.github.nanomuse.ui.home.MuseTones

/** The second line under the installed version: downloading, verifying, ready, latest, or failed. */
@Composable
private fun statusLine(s: UpdateCheck.State): String = when {
    s.downloading -> {
        val pct = (s.downloadProgress * 100).toInt().coerceIn(0, 100)
        stringResource(R.string.nm_version_downloading, pct)
    }
    s.verifying -> stringResource(R.string.nm_version_verifying)
    s.readyApkPath != null && s.newer -> stringResource(R.string.nm_version_ready, s.latest.orEmpty())
    s.downloadError != null && s.newer -> stringResource(R.string.nm_version_download_failed)
    s.checking -> stringResource(R.string.nm_version_checking)
    s.failed || s.latest == null -> stringResource(R.string.nm_version_failed)
    s.newer -> stringResource(R.string.nm_version_out, s.latest.orEmpty())
    else -> stringResource(R.string.nm_version_have, s.latest.orEmpty())
}

/** A stale index or failed verification requires a fresh check before another download. */
private fun onTap(context: Context, s: UpdateCheck.State) {
    if (s.downloading || s.verifying || s.checking) return
    if (s.newer && s.downloadError == null && !s.failed) {
        UpdateCheck.downloadAndInstall(context)
    } else {
        UpdateCheck.checkNow(context)
    }
}

/** Reads the kept state and runs the daily check the first time the row is on screen. */
@Composable
private fun rememberVersionState(): UpdateCheck.State {
    val context = LocalContext.current
    val state by UpdateCheck.state.collectAsState()
    LaunchedEffect(Unit) { UpdateCheck.refreshIfStale(context) }
    return state ?: UpdateCheck.load(context)
}

/**
 * Settings → About: "Version — nanoMuse 1.0.12 (59)" with the latest release under it, direct
 * in-app APK download with progress and SHA-256 verification, and Install pill when ready.
 */
@Composable
fun VersionRow() {
    val context = LocalContext.current
    val s = rememberVersionState()
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clickable { onTap(context, s) }
            .heightIn(min = 54.dp)
            .padding(horizontal = 16.dp, vertical = 10.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(Icons.Outlined.SystemUpdate, contentDescription = null, tint = MaterialTheme.colorScheme.onSurface, modifier = Modifier.size(22.dp))
            Spacer(Modifier.width(14.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    text = stringResource(R.string.nm_version_title),
                    fontSize = 16.sp,
                    lineHeight = 21.sp,
                    color = MaterialTheme.colorScheme.onSurface,
                )
                Text(
                    text = statusLine(s),
                    fontSize = 13.sp,
                    lineHeight = 18.sp,
                    color = if (s.downloadError != null && s.newer) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Spacer(Modifier.width(12.dp))
            if (s.newer) {
                val pillText = when {
                    s.downloading -> "${(s.downloadProgress * 100).toInt().coerceIn(0, 100)}%"
                    s.verifying -> "…"
                    s.readyApkPath != null -> stringResource(R.string.nm_version_install)
                    else -> stringResource(R.string.nm_version_update)
                }
                Surface(shape = CircleShape, color = MuseTones.action) {
                    Text(
                        text = pillText,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Medium,
                        color = Color.White,
                        modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp),
                    )
                }
            } else {
                Text(
                    text = stringResource(R.string.nm_settings_version, BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE),
                    fontSize = 14.sp,
                    lineHeight = 18.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                )
            }
        }
        if (s.downloading || s.verifying) {
            Spacer(Modifier.height(8.dp))
            if (s.verifying || s.downloadProgress <= 0f) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
            } else {
                LinearProgressIndicator(
                    progress = { s.downloadProgress.coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

/**
 * The same two lines, centred, for the About page's head: the installed build, then the
 * latest (tap to check again, or to download and install directly in-app).
 */
@Composable
fun VersionLines(modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val s = rememberVersionState()
    Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
        val version = stringResource(R.string.nm_settings_version, BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE)
        val channel = if (!BuildConfig.DEBUG && BuildConfig.NM_RELEASE_KEY) "Release" else "Debug"
        val fingerprint by produceState<String?>(null, context) {
            value = withContext(Dispatchers.IO) { UpdateCheck.signingFingerprint(context) }
        }
        val build = listOfNotNull(channel, BuildConfig.NM_REVISION, fingerprint?.take(12))
            .filter { it.isNotBlank() }.joinToString(" · ")
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier.clickable(onClickLabel = stringResource(R.string.nm_table_copy)) {
                context.getSystemService(ClipboardManager::class.java)
                    ?.setPrimaryClip(ClipData.newPlainText("nanoMuse", "$version · $channel · ${BuildConfig.NM_REVISION}" +
                        (fingerprint?.let { " · SHA-256 $it" } ?: "")))
                if (android.os.Build.VERSION.SDK_INT < 33) {
                    Toast.makeText(context, R.string.nm_sysfile_copied, Toast.LENGTH_SHORT).show()
                }
            }.heightIn(min = 48.dp),
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(version, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(build, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Spacer(Modifier.width(8.dp))
            Icon(Icons.Outlined.ContentCopy, null, Modifier.size(16.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Text(
            text = if (s.newer && !s.failed && !s.checking && !s.downloading && !s.verifying && s.readyApkPath == null && s.downloadError == null) {
                stringResource(R.string.nm_version_out_update, s.latest.orEmpty())
            } else {
                statusLine(s)
            },
            style = MaterialTheme.typography.bodyMedium,
            color = if (s.newer) MuseTones.action else MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
            modifier = Modifier.clickable { onTap(context, s) }.padding(horizontal = 8.dp, vertical = 2.dp),
        )
    }
}
