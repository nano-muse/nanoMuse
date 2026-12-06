package io.github.nanomuse.ui.guard

import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.res.stringResource
import com.openminis.app.R
import com.openminis.app.ui.settings.SettingsChoiceRow
import com.openminis.app.ui.settings.SettingsSection
import io.github.nanomuse.guard.SafetyLevel
import io.github.nanomuse.guard.SafetyLevels

@Composable
fun SafetyLevelSection() {
    val selected by SafetyLevels.level.collectAsState()
    val levels = listOf(
        SafetyLevel.CAUTIOUS to R.string.nm_safety_cautious,
        SafetyLevel.BALANCED to R.string.nm_safety_balanced,
        SafetyLevel.UNATTENDED to R.string.nm_safety_unattended,
    )
    SettingsSection(
        header = stringResource(R.string.nm_safety_level),
        footer = stringResource(when (selected) {
            SafetyLevel.CAUTIOUS -> R.string.nm_safety_cautious_detail
            SafetyLevel.BALANCED -> R.string.nm_safety_balanced_detail
            SafetyLevel.UNATTENDED -> R.string.nm_safety_unattended_detail
            SafetyLevel.LEGACY_UNATTENDED -> R.string.nm_safety_unattended_upgrade
        }),
    ) {
        levels.forEachIndexed { index, (level, title) ->
            SettingsChoiceRow(
                title = stringResource(title),
                selected = level == selected,
                onSelect = { SafetyLevels.select(level) },
                showDivider = index < levels.lastIndex,
            )
        }
    }
}
