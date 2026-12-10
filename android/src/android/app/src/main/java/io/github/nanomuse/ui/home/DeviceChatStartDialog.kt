package io.github.nanomuse.ui.home

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ChatBubbleOutline
import androidx.compose.material.icons.outlined.Computer
import androidx.compose.material.icons.outlined.Smartphone
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.openminis.app.R
import com.openminis.app.ui.theme.ChatColors
import io.github.nanomuse.hub.Device

/** Shared destination chooser for the normal new-chat action and Devices (online devices only). */
@Composable
internal fun DeviceChatStartDialog(
    devices: List<Device>,
    onLocal: () -> Unit,
    onDevice: (Device) -> Unit,
    onDismiss: () -> Unit,
    showLocal: Boolean = true,
) {
    val onlineDevices = devices.filter { it.kind != "web" && it.online }
    AlertDialog(
        onDismissRequest = onDismiss,
        shape = RoundedCornerShape(24.dp),
        containerColor = MuseTones.surface,
        title = {
            Text(
                text = stringResource(R.string.nm_drawer_new_chat),
                fontSize = 18.sp,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSurface,
            )
        },
        text = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 440.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (showLocal) {
                    DeviceStartRow(
                        icon = Icons.Outlined.ChatBubbleOutline,
                        title = stringResource(R.string.nm_device_chat_here),
                        subtitle = null,
                        showOnlineDot = false,
                        modifier = Modifier.testTag("device-chat-local"),
                        onClick = onLocal,
                    )
                }
                onlineDevices.forEach { device ->
                    val extra = if ("task.status" !in device.actions) {
                        stringResource(R.string.nm_hub_err_unknown_action)
                    } else {
                        null
                    }
                    val subtitle = buildString {
                        append(device.id.takeLast(6))
                        if (extra != null) {
                            append(" · ")
                            append(extra)
                        }
                    }
                    DeviceStartRow(
                        icon = if (device.isPhone) Icons.Outlined.Smartphone else Icons.Outlined.Computer,
                        title = device.name,
                        subtitle = subtitle,
                        showOnlineDot = true,
                        modifier = Modifier.testTag("device-chat-target:${device.id}"),
                        onClick = { onDevice(device) },
                    )
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text(
                    text = stringResource(android.R.string.cancel),
                    color = ChatColors.secondaryText,
                )
            }
        },
    )
}

@Composable
private fun DeviceStartRow(
    icon: ImageVector,
    title: String,
    subtitle: String?,
    showOnlineDot: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val rowBg = if (MuseTones.isDark) Color(0xFF232325) else Color(0xFFF5F5F7)
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = rowBg,
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .clickable(onClick = onClick),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(
                imageVector = icon,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.size(20.dp),
            )
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    text = title,
                    fontSize = 15.sp,
                    fontWeight = FontWeight.Medium,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (!subtitle.isNullOrBlank()) {
                    Text(
                        text = subtitle,
                        fontSize = 12.sp,
                        color = ChatColors.secondaryText,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            if (showOnlineDot) {
                Spacer(Modifier.width(8.dp))
                Box(
                    modifier = Modifier
                        .size(8.dp)
                        .clip(CircleShape)
                        .background(Color(0xFF34C759)),
                )
            }
        }
    }
}
