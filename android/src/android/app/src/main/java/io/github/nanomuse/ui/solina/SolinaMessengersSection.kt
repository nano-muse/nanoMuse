package io.github.nanomuse.ui.solina

import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import com.openminis.app.R
import com.openminis.app.ui.settings.SettingsRow
import com.openminis.app.ui.settings.SettingsSection
import com.openminis.app.ui.settings.SettingsSwitchRow
import io.github.nanomuse.solina.Automation
import io.github.nanomuse.solina.Messengers
import io.github.nanomuse.solina.SolinaPrefs

/**
 * Settings → Permissions, messengers half (items 3, 4, 10, 20, 26). Every messenger is
 * switched on separately; reading is invisible by default and opening a chat is a
 * separate, revocable permission per app.
 */
@Composable
fun SolinaMessengersSection() {
    val context = LocalContext.current
    val state by SolinaPrefs.state.collectAsState()
    var refresh by remember { mutableStateOf(0) }
    val rules = remember(refresh) { Automation.rules(context) }

    SettingsSection(
        header = stringResource(R.string.nm_solina_messengers),
        footer = stringResource(R.string.nm_solina_messengers_footer),
    ) {
        Messengers.apps.forEachIndexed { index, app ->
            val enabled = remember(refresh, state) { Messengers.isEnabled(context, app) }
            val mayOpen = remember(refresh, state) { Messengers.mayOpen(context, app) }
            SettingsSwitchRow(
                title = app.label,
                subtitle = stringResource(R.string.nm_solina_messenger_detail),
                checked = enabled,
                onCheckedChange = {
                    Messengers.setEnabled(context, app, it)
                    refresh++
                },
                showDivider = index < Messengers.apps.lastIndex || enabled,
            )
            if (enabled) {
                SettingsSwitchRow(
                    title = stringResource(R.string.nm_solina_messenger_open, app.label),
                    subtitle = stringResource(R.string.nm_solina_messenger_open_detail),
                    checked = mayOpen,
                    onCheckedChange = {
                        Messengers.setMayOpen(context, app, it)
                        refresh++
                    },
                    showDivider = index < Messengers.apps.lastIndex,
                )
            }
        }
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_translate_voice),
        footer = stringResource(R.string.nm_solina_translate_voice_footer),
    ) {
        SettingsSwitchRow(
            title = stringResource(R.string.nm_solina_live_translate),
            subtitle = stringResource(R.string.nm_solina_live_translate_detail),
            checked = state.liveTranslate,
            onCheckedChange = { SolinaPrefs.setLiveTranslate(it) },
        )
        SettingsSwitchRow(
            title = stringResource(R.string.nm_solina_hands_free),
            subtitle = stringResource(R.string.nm_solina_hands_free_detail),
            checked = state.handsFree,
            onCheckedChange = { SolinaPrefs.setHandsFree(it) },
            showDivider = false,
        )
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_automation),
        footer = stringResource(R.string.nm_solina_automation_footer),
    ) {
        if (rules.isEmpty()) {
            SettingsRow(
                title = stringResource(R.string.nm_solina_automation_empty),
                showChevron = false,
                showDivider = false,
            )
        }
        rules.forEachIndexed { index, rule ->
            SettingsSwitchRow(
                title = rule.action.take(60),
                subtitle = rule.trigger.name + if (rule.time.isNotBlank()) " " + rule.time else "",
                checked = rule.enabled,
                onCheckedChange = {
                    Automation.setEnabled(context, rule.id, it)
                    refresh++
                },
                showDivider = index < rules.lastIndex,
            )
        }
    }
}
