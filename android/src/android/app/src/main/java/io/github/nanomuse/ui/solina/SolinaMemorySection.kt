package io.github.nanomuse.ui.solina

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import com.openminis.app.R
import com.openminis.app.ui.settings.SettingsRow
import com.openminis.app.ui.settings.SettingsSection
import io.github.nanomuse.solina.Caps
import io.github.nanomuse.solina.MemoryStore
import io.github.nanomuse.solina.PersianSkills

/**
 * Settings → Permissions, memory half (items 18, 19, 21, 22, 23): visible memory with
 * source and Jalali date, one-tap connectors including Iranian services, cost/data/
 * battery caps, encrypted backup, and ready Persian skills.
 */
@Composable
fun SolinaMemorySection() {
    val context = LocalContext.current
    var refresh by remember { mutableStateOf(0) }
    val memories = remember(refresh) { MemoryStore.entries(context) }
    val caps = remember(refresh) { Caps.limits(context) }
    var confirmForget by remember { mutableStateOf(false) }
    var backupPassword by remember { mutableStateOf<String?>(null) }

    SettingsSection(
        header = stringResource(R.string.nm_solina_memory),
        footer = stringResource(R.string.nm_solina_memory_footer),
    ) {
        if (memories.isEmpty()) {
            SettingsRow(
                title = stringResource(R.string.nm_solina_memory_empty),
                showChevron = false,
            )
        }
        memories.forEach { entry ->
            SettingsRow(
                title = entry.text.take(80),
                subtitle = entry.jalaliDate() + " · " + entry.source,
                onClick = {
                    MemoryStore.delete(context, entry.id)
                    refresh++
                },
                showChevron = false,
            )
        }
        SettingsRow(
            title = stringResource(R.string.nm_solina_memory_forget),
            subtitle = stringResource(R.string.nm_solina_memory_forget_detail),
            onClick = { confirmForget = true },
            showDivider = false,
        )
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_connectors),
        footer = stringResource(R.string.nm_solina_connectors_footer),
    ) {
        listOf(
            "GitHub", "Telegram", "Bale", "Eitaa", "Rubika", "WhatsApp", "Instagram",
            "Gmail", "Google Calendar", "Google Drive",
        ).forEachIndexed { index, name ->
            SettingsRow(
                title = name,
                subtitle = stringResource(R.string.nm_solina_connector_detail),
                showChevron = false,
                showDivider = index < 9,
            )
        }
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_caps),
        footer = stringResource(R.string.nm_solina_caps_footer),
    ) {
        SettingsRow(
            title = stringResource(R.string.nm_solina_cap_cost),
            subtitle = if (caps.dailyCostUsd <= 0) {
                stringResource(R.string.nm_solina_cap_none)
            } else {
                "$" + caps.dailyCostUsd
            },
            onClick = {
                val next = when {
                    caps.dailyCostUsd <= 0 -> 1.0
                    caps.dailyCostUsd < 5 -> 5.0
                    caps.dailyCostUsd < 20 -> 20.0
                    else -> 0.0
                }
                Caps.save(context, caps.copy(dailyCostUsd = next))
                refresh++
            },
        )
        SettingsRow(
            title = stringResource(R.string.nm_solina_cap_data),
            subtitle = if (caps.dailyDataMb <= 0) {
                stringResource(R.string.nm_solina_cap_none)
            } else {
                caps.dailyDataMb.toString() + " MB"
            },
            onClick = {
                val next = when {
                    caps.dailyDataMb <= 0 -> 500
                    caps.dailyDataMb < 2000 -> 2000
                    caps.dailyDataMb < 10000 -> 10000
                    else -> 0
                }
                Caps.save(context, caps.copy(dailyDataMb = next))
                refresh++
            },
        )
        SettingsRow(
            title = stringResource(R.string.nm_solina_cap_battery),
            subtitle = if (caps.dailyBatteryPercent <= 0) {
                stringResource(R.string.nm_solina_cap_none)
            } else {
                caps.dailyBatteryPercent.toString() + "%"
            },
            onClick = {
                val next = when {
                    caps.dailyBatteryPercent <= 0 -> 20
                    caps.dailyBatteryPercent < 50 -> 50
                    else -> 0
                }
                Caps.save(context, caps.copy(dailyBatteryPercent = next))
                refresh++
            },
            showDivider = false,
        )
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_backup_skills),
        footer = stringResource(R.string.nm_solina_backup_skills_footer),
    ) {
        SettingsRow(
            title = stringResource(R.string.nm_solina_backup),
            subtitle = stringResource(R.string.nm_solina_backup_detail),
            onClick = { backupPassword = "" },
        )
        PersianSkills.ready.forEachIndexed { index, skill ->
            SettingsRow(
                title = skill.titleFa,
                subtitle = skill.detailFa,
                showChevron = false,
                showDivider = index < PersianSkills.ready.lastIndex,
            )
        }
    }

    if (confirmForget) {
        AlertDialog(
            onDismissRequest = { confirmForget = false },
            title = { Text(stringResource(R.string.nm_solina_memory_forget)) },
            text = { Text(stringResource(R.string.nm_solina_memory_forget_detail)) },
            confirmButton = {
                TextButton(onClick = {
                    MemoryStore.forgetAll(context)
                    confirmForget = false
                    refresh++
                }) { Text(stringResource(R.string.nm_solina_memory_forget)) }
            },
            dismissButton = {
                TextButton(onClick = { confirmForget = false }) {
                    Text(stringResource(android.R.string.cancel))
                }
            },
        )
    }

    backupPassword?.let { password ->
        AlertDialog(
            onDismissRequest = { backupPassword = null },
            title = { Text(stringResource(R.string.nm_solina_backup)) },
            text = {
                OutlinedTextField(
                    value = password,
                    onValueChange = { backupPassword = it },
                    label = { Text(stringResource(R.string.nm_solina_backup_password)) },
                )
            },
            confirmButton = {
                TextButton(
                    enabled = password.length >= 8,
                    onClick = {
                        shareEncryptedBackup(context, password)
                        backupPassword = null
                    },
                ) { Text(stringResource(R.string.nm_solina_backup_make)) }
            },
            dismissButton = {
                TextButton(onClick = { backupPassword = null }) {
                    Text(stringResource(android.R.string.cancel))
                }
            },
        )
    }
}

private fun shareEncryptedBackup(context: android.content.Context, password: String) {
    val payload = org.json.JSONObject()
        .put("memory", org.json.JSONArray(io.github.nanomuse.solina.MemoryStore.exportJson(context)))
        .put(
            "audit",
            io.github.nanomuse.solina.AuditLog.recent(500).joinToString("\n") {
                "${it.atMillis} ${it.action} ${it.detail} ${it.result}"
            },
        )
        .put("jalali", io.github.nanomuse.solina.JalaliCalendar.today().toString())
        .toString()
    val blob = io.github.nanomuse.solina.BackupCrypto.encrypt(
        payload.toByteArray(Charsets.UTF_8),
        password.toCharArray(),
    )
    val file = java.io.File(context.cacheDir, "solina-backup.bin")
    file.writeBytes(blob)
    val uri = androidx.core.content.FileProvider.getUriForFile(
        context,
        context.packageName + ".fileprovider",
        file,
    )
    val intent = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
        type = "application/octet-stream"
        putExtra(android.content.Intent.EXTRA_STREAM, uri)
        addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    context.startActivity(android.content.Intent.createChooser(intent, null))
    io.github.nanomuse.solina.AuditLog.record("backup", "encrypted backup shared", "done")
}
