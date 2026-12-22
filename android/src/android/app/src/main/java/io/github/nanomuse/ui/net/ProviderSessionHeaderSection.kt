package io.github.nanomuse.ui.net

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import com.openminis.app.R
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.logging.AppLogger
import com.openminis.app.ui.settings.SettingsSection
import com.openminis.app.ui.settings.SettingsSwitchRow
import io.github.nanomuse.net.ProviderSessionHeader

/**
 * Opt-in per-provider `X-Session-Id` toggle shown inside ProviderDetailScreen.
 * Hidden for nanoMuse Cloud, decode-only provider types, and official OAuth providers without
 * a custom base URL.
 */
@Composable
fun ProviderSessionHeaderSection(instance: ProviderInstance) {
    val context = LocalContext.current
    if (!ProviderSessionHeader.supports(context, instance)) return
    var enabled by remember(instance.id) {
        mutableStateOf(ProviderSessionHeader.isEnabled(context, instance.id))
    }
    SettingsSection(
        header = stringResource(R.string.nm_provider_session_header_section),
        footer = stringResource(R.string.nm_provider_session_header_footer),
    ) {
        SettingsSwitchRow(
            title = stringResource(R.string.nm_provider_session_header_switch),
            checked = enabled,
            onCheckedChange = { on ->
                enabled = on
                ProviderSessionHeader.setEnabled(context, instance.id, on)
                AppLogger.info("ProviderSessionHeader", "Set session header enabled=$on for ${instance.id}")
            },
            showDivider = false,
        )
    }
}
