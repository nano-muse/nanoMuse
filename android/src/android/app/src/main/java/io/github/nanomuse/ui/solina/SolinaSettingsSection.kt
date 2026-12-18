package io.github.nanomuse.ui.solina

import android.app.Activity
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import com.openminis.app.R
import com.openminis.app.ui.settings.SettingsChoiceRow
import com.openminis.app.ui.settings.SettingsRow
import com.openminis.app.ui.settings.SettingsSection
import com.openminis.app.ui.settings.SettingsSwitchRow
import io.github.nanomuse.avatar.ImageGen
import io.github.nanomuse.guard.DeviceCredential
import io.github.nanomuse.solina.RootAccess
import io.github.nanomuse.solina.SolinaPrefs
import io.github.nanomuse.solina.SolinaProfile
import kotlinx.coroutines.launch

/**
 * Settings → Permissions: the Solina switches (items 1, 13, 14, 16). Age confirmation and
 * the adult section are opt-in and revocable here; the adult section additionally asks for
 * the device lock. Root is requested from the phone's root manager. The same keys are in
 * minis-config, so the user can flip them by telling the agent in chat.
 */
@Composable
fun SolinaSettingsSection() {
    val context = LocalContext.current
    val state by SolinaPrefs.state.collectAsState()
    val rootStatus by RootAccess.status.collectAsState()
    val scope = rememberCoroutineScope()
    val child = state.profile == SolinaProfile.CHILD

    SettingsSection(
        header = stringResource(R.string.nm_solina_section),
        footer = stringResource(R.string.nm_solina_section_footer),
    ) {
        SettingsSwitchRow(
            title = stringResource(R.string.nm_solina_age18),
            subtitle = stringResource(R.string.nm_solina_age18_detail),
            checked = state.age18Confirmation,
            enabled = !child,
            onCheckedChange = { SolinaPrefs.setAge18Confirmation(it) },
        )
        SettingsSwitchRow(
            title = stringResource(R.string.nm_solina_adult),
            subtitle = stringResource(R.string.nm_solina_adult_detail),
            checked = state.adultSection && state.age18Confirmation,
            enabled = !child && state.profile != SolinaProfile.WORK,
            onCheckedChange = { on ->
                if (!on) {
                    SolinaPrefs.setAdultSection(false)
                } else {
                    val activity = context as? Activity
                    if (activity != null && DeviceCredential.promptsItself()) {
                        DeviceCredential.confirm(
                            activity,
                            context.getString(R.string.nm_solina_adult),
                            context.getString(R.string.nm_solina_adult_confirm),
                        ) { ok -> if (ok) SolinaPrefs.setAdultSection(true) }
                    } else {
                        SolinaPrefs.setAdultSection(true)
                    }
                }
            },
        )
        // Item 14: which already-configured image provider/model adult image requests
        // go to, so the chat model does not pre-refuse them.
        if (state.adultSection && !child) {
            SettingsRow(
                title = stringResource(R.string.nm_solina_adult_image),
                subtitle = stringResource(R.string.nm_solina_adult_image_detail),
                showChevron = false,
            )
            SettingsChoiceRow(
                title = stringResource(R.string.nm_solina_adult_image_none),
                selected = state.adultImageProviderId.isBlank(),
                onSelect = { SolinaPrefs.setAdultImageProvider("", "") },
            )
            val providers = ImageGen.eligibleInstances(context)
            providers.forEach { inst ->
                SettingsChoiceRow(
                    title = inst.label,
                    selected = state.adultImageProviderId == inst.id,
                    onSelect = {
                        SolinaPrefs.setAdultImageProvider(
                            inst.id, ImageGen.suggestedModel(context, inst),
                        )
                    },
                )
            }
            providers.firstOrNull { it.id == state.adultImageProviderId }?.let { inst ->
                SettingsRow(
                    title = stringResource(R.string.nm_solina_adult_image_model),
                    showChevron = false,
                )
                ImageGen.availableModels(context, inst).forEach { model ->
                    SettingsChoiceRow(
                        title = model,
                        selected = state.adultImageModel == model,
                        onSelect = { SolinaPrefs.setAdultImageProvider(inst.id, model) },
                    )
                }
            }
        }
        SettingsSwitchRow(
            title = stringResource(R.string.nm_solina_root),
            subtitle = when {
                rootStatus.granted -> stringResource(
                    R.string.nm_solina_root_granted,
                    rootStatus.manager?.label ?: "root",
                )
                rootStatus.manager != null -> stringResource(
                    R.string.nm_solina_root_manager,
                    rootStatus.manager!!.label,
                )
                else -> stringResource(R.string.nm_solina_root_none)
            },
            checked = state.rootAccess,
            onCheckedChange = { on ->
                SolinaPrefs.setRootAccess(on)
                if (on) scope.launch { RootAccess.request(context) }
            },
            showDivider = false,
        )
    }

    SettingsSection(
        header = stringResource(R.string.nm_solina_profile),
        footer = stringResource(R.string.nm_solina_profile_footer),
    ) {
        val profiles = listOf(
            SolinaProfile.PERSONAL to R.string.nm_solina_profile_personal,
            SolinaProfile.WORK to R.string.nm_solina_profile_work,
            SolinaProfile.CHILD to R.string.nm_solina_profile_child,
            SolinaProfile.GUEST to R.string.nm_solina_profile_guest,
        )
        profiles.forEachIndexed { index, (profile, title) ->
            SettingsChoiceRow(
                title = stringResource(title),
                selected = state.profile == profile,
                onSelect = { SolinaPrefs.setProfile(profile) },
                showDivider = index < profiles.lastIndex,
            )
        }
        if (child) {
            SettingsRow(
                title = stringResource(R.string.nm_solina_profile_child_note),
                showChevron = false,
                showDivider = false,
            )
        }
    }
}
