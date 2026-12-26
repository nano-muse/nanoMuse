package io.github.nanomuse.ui.avatar

import android.content.ActivityNotFoundException
import android.graphics.Bitmap
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts.PickVisualMedia
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Image as ImageIcon
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.openminis.app.R
import io.github.nanomuse.avatar.OwnPhoto
import io.github.nanomuse.ui.home.avatarDiscColor
import kotlinx.coroutines.launch

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun OwnPhotoChooser(selection: OwnPhoto.Selection) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var preview by remember { mutableStateOf<Bitmap?>(null) }
    var busy by remember { mutableStateOf(false) }

    fun failed() {
        Toast.makeText(context, R.string.nm_own_photo_failed, Toast.LENGTH_LONG).show()
    }

    fun pickerUnavailable() {
        Toast.makeText(context, R.string.nm_own_photo_picker_unavailable, Toast.LENGTH_LONG).show()
    }

    fun save(bitmap: Bitmap?) {
        busy = true
        preview = null
        scope.launch {
            if (!OwnPhoto.replace(selection, bitmap)) failed()
            busy = false
        }
    }

    val picker = rememberLauncherForActivityResult(PickVisualMedia()) { uri ->
        if (uri == null || selection !== OwnPhoto.current.value) return@rememberLauncherForActivityResult
        busy = true
        scope.launch {
            val photo = OwnPhoto.preview(context, uri)
            if (selection !== OwnPhoto.current.value) return@launch
            preview = photo
            if (photo == null) failed()
            busy = false
        }
    }

    FlowRow(horizontalArrangement = Arrangement.Center) {
        TextButton(
            enabled = !busy,
            onClick = {
                try {
                    picker.launch(PickVisualMediaRequest(PickVisualMedia.ImageOnly))
                } catch (_: ActivityNotFoundException) {
                    pickerUnavailable()
                } catch (_: SecurityException) {
                    pickerUnavailable()
                }
            },
        ) {
            if (busy) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
            else Icon(Icons.Outlined.ImageIcon, contentDescription = null, modifier = Modifier.size(18.dp))
            Spacer(Modifier.width(6.dp))
            Text(stringResource(R.string.nm_own_photo_choose))
        }
        if (selection.image != null) {
            TextButton(onClick = { save(null) }, enabled = !busy) {
                Text(stringResource(R.string.nm_own_photo_remove))
            }
        }
    }
    if (selection.image != null) {
        Text(
            stringResource(R.string.nm_own_photo_local),
            modifier = Modifier.padding(horizontal = 20.dp),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
        )
    }
    preview?.let { photo ->
        AlertDialog(
            onDismissRequest = { preview = null },
            icon = {
                Image(
                    photo.asImageBitmap(),
                    contentDescription = stringResource(R.string.nm_avatar_title),
                    modifier = Modifier.size(148.dp).clip(CircleShape).background(avatarDiscColor()),
                )
            },
            title = { Text(stringResource(R.string.nm_own_clip_preview_title)) },
            text = { Text(stringResource(R.string.nm_own_photo_local)) },
            confirmButton = {
                TextButton(onClick = { save(photo) }) { Text(stringResource(R.string.nm_own_clip_use)) }
            },
            dismissButton = {
                TextButton(onClick = { preview = null }) { Text(stringResource(R.string.nm_cancel)) }
            },
        )
    }
}
