package io.github.nanomuse.ui.solina

import android.content.Intent
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.core.content.FileProvider
import com.openminis.app.R
import com.openminis.app.logging.AppLogger
import com.openminis.app.ui.settings.SettingsRow
import com.openminis.app.ui.settings.SettingsSection
import com.openminis.app.ui.settings.SettingsSwitchRow
import io.github.nanomuse.guard.Grants
import io.github.nanomuse.solina.AuditLog
import io.github.nanomuse.solina.HealthCheck
import io.github.nanomuse.solina.JalaliCalendar
import io.github.nanomuse.solina.LogRedactor
import io.github.nanomuse.solina.SolinaPrefs
import java.io.File

/**
 * Settings → Permissions, diagnostics half (items 2, 17, 25, 27): today's Jalali date,
 * the health checks, the big stop switch, the audit book with undo, and safe log export
 * with preview. The full log never leaves the phone; only the redacted file is shared,
 * and only when the user taps share.
 */
@Composable
fun SolinaDiagnosticsSection() {
    val context = LocalContext.current
    val state by SolinaPrefs.state.collectAsState()
    var exportPreview by remember { mutableStateOf<LogRedactor.Result?>(null) }
    var exportLevel by remember { mutableStateOf(LogRedactor.Level.SAFE_SUMMARY) }
    val today = JalaliCalendar.today()
    val holiday = JalaliCalendar.holiday(today)
    val checks = remember(state) { HealthCheck.run(context) }
    val audit = remember(state) { AuditLog.recent(10) }

    SettingsSection(
        header = stringResource(R.string.nm_solina_diag),
        footer = stringResource(R.string.nm_solina_diag_footer),
    ) {
        SettingsRow(
            title = stringResource(R.string.nm_solina_today_jalali),
            subtitle = today.toString() + (holiday?.let { " · $it" } ?: ""),
            showChevron = false,
        )
        checks.forEach { check ->
            SettingsRow(
                title = check.id,
                subtitle = check.detail,
                showChevron = false,
            )
        }
        SettingsSwitchRow(
            title = stringResource(R.string.nm_solina_stop_all),
            subtitle = stringResource(R.string.nm_solina_stop_all_detail),
            checked = state.stopAll,
            onCheckedChange = { SolinaPrefs.setStopAll(it) },
            showDivider = false,
        )
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_audit),
        footer = stringResource(R.string.nm_solina_audit_footer),
    ) {
        if (audit.isEmpty()) {
            SettingsRow(
                title = stringResource(R.string.nm_solina_audit_empty),
                showChevron = false,
                showDivider = false,
            )
        }
        audit.forEachIndexed { index, entry ->
            SettingsRow(
                title = entry.action + " · " + entry.result,
                subtitle = entry.jalaliTime() + " · " + entry.detail.take(80),
                onClick = entry.undo?.let { undo ->
                    {
                        if (undo.startsWith("revoke-grant:")) {
                            Grants.revoke(undo.removePrefix("revoke-grant:"))
                            AuditLog.record("undo", undo, "done")
                        }
                    }
                },
                showChevron = entry.undo != null,
                showDivider = index < audit.lastIndex,
            )
        }
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_log_export),
        footer = stringResource(R.string.nm_solina_log_export_footer),
    ) {
        SettingsRow(
            title = stringResource(R.string.nm_solina_log_safe),
            subtitle = stringResource(R.string.nm_solina_log_safe_detail),
            onClick = {
                exportLevel = LogRedactor.Level.SAFE_SUMMARY
                exportPreview = buildExport(context, LogRedactor.Level.SAFE_SUMMARY)
            },
        )
        SettingsRow(
            title = stringResource(R.string.nm_solina_log_technical),
            subtitle = stringResource(R.string.nm_solina_log_technical_detail),
            onClick = {
                exportLevel = LogRedactor.Level.TECHNICAL_REDACTED
                exportPreview = buildExport(context, LogRedactor.Level.TECHNICAL_REDACTED)
            },
            showDivider = false,
        )
    }

    exportPreview?.let { result ->
        AlertDialog(
            onDismissRequest = { exportPreview = null },
            title = { Text(stringResource(R.string.nm_solina_log_preview)) },
            text = {
                Text(
                    stringResource(
                        R.string.nm_solina_log_preview_detail,
                        result.redactions,
                    ) + if (result.stillSuspicious.isNotEmpty()) {
                        "\n" + stringResource(R.string.nm_solina_log_suspicious)
                    } else {
                        ""
                    } + "\n\n" + result.text.take(1500),
                )
            },
            confirmButton = {
                TextButton(
                    enabled = result.stillSuspicious.isEmpty(),
                    onClick = {
                        shareExport(context, result.text)
                        exportPreview = null
                    },
                ) { Text(stringResource(R.string.nm_solina_log_share)) }
            },
            dismissButton = {
                TextButton(onClick = { exportPreview = null }) {
                    Text(stringResource(android.R.string.cancel))
                }
            },
        )
    }
}

private fun buildExport(
    context: android.content.Context,
    level: LogRedactor.Level,
): LogRedactor.Result {
    val auditText = AuditLog.recent(200).joinToString("\n") {
        "${it.jalaliTime()} ${it.action} ${it.detail} -> ${it.result}"
    }
    val appLog = AppLogger.listLogFiles().maxByOrNull { it.lastModified() }
        ?.let { AppLogger.readLog(it.name) } ?: ""
    val version = runCatching {
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "?"
    }.getOrDefault("?")
    return LogRedactor.buildExport(
        level = level,
        summaryFa = AuditLog.recent(5).joinToString("\n") { "${it.action}: ${it.result}" },
        technicalLog = auditText + "\n" + appLog,
        appVersion = version,
        device = android.os.Build.MANUFACTURER + " " + android.os.Build.MODEL +
            " Android " + android.os.Build.VERSION.RELEASE,
    )
}

private fun shareExport(context: android.content.Context, text: String) {
    val file = File(context.cacheDir, "solina-log.txt")
    file.writeText(text)
    val uri = FileProvider.getUriForFile(
        context,
        context.packageName + ".fileprovider",
        file,
    )
    val intent = Intent(Intent.ACTION_SEND).apply {
        type = "text/plain"
        putExtra(Intent.EXTRA_STREAM, uri)
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    context.startActivity(Intent.createChooser(intent, null))
}
