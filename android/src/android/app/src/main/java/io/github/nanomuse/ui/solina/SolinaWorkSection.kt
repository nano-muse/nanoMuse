package io.github.nanomuse.ui.solina

import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.res.stringResource
import com.openminis.app.R
import com.openminis.app.ui.settings.SettingsRow
import com.openminis.app.ui.settings.SettingsSection
import com.openminis.app.ui.settings.SettingsSwitchRow
import io.github.nanomuse.solina.SolinaPrefs

/**
 * Settings → Permissions, work half (items 11, 12, 15, 24): what the browser, terminal,
 * download manager, fast repo route and multi-agent supervisor can do, and the
 * Wi-Fi-only download switch.
 */
@Composable
fun SolinaWorkSection() {
    val state by SolinaPrefs.state.collectAsState()
    SettingsSection(
        header = stringResource(R.string.nm_solina_work),
        footer = stringResource(R.string.nm_solina_work_footer),
    ) {
        SettingsRow(
            title = stringResource(R.string.nm_solina_browser_terminal),
            subtitle = stringResource(R.string.nm_solina_browser_terminal_detail),
            showChevron = false,
        )
        SettingsRow(
            title = stringResource(R.string.nm_solina_repo_speed),
            subtitle = stringResource(R.string.nm_solina_repo_speed_detail),
            showChevron = false,
        )
        SettingsRow(
            title = stringResource(R.string.nm_solina_multi_agent),
            subtitle = stringResource(R.string.nm_solina_multi_agent_detail),
            showChevron = false,
        )
        SettingsSwitchRow(
            title = stringResource(R.string.nm_solina_wifi_only),
            subtitle = stringResource(R.string.nm_solina_wifi_only_detail),
            checked = state.wifiOnlyDownloads,
            onCheckedChange = { SolinaPrefs.setWifiOnlyDownloads(it) },
            showDivider = false,
        )
    }
}
