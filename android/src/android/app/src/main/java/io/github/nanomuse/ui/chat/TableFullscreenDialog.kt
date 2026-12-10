package io.github.nanomuse.ui.chat

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.ContextWrapper
import android.content.pm.ActivityInfo
import android.widget.Toast
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.ScreenRotation
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.openminis.app.R
import com.openminis.app.ui.theme.ChatColors

/**
 * Full-screen Markdown table viewer with portrait / landscape rotation toggle,
 * 2D scrolling, text selection, and Markdown copy. Restores the activity's
 * previous orientation when dismissed.
 */
@Composable
fun TableFullscreenDialog(
    headers: List<String>,
    rows: List<List<String>>,
    rawMarkdown: String,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    val activity = remember(context) { context.findActivity() }
    val colCount = remember(headers, rows) {
        maxOf(headers.size, rows.maxOfOrNull { it.size } ?: 0)
    }
    if (colCount == 0) {
        onDismiss()
        return
    }
    val allRows = remember(headers, rows) {
        buildList {
            if (headers.isNotEmpty()) add(headers)
            addAll(rows)
        }
    }

    var landscape by remember { mutableStateOf(false) }
    DisposableEffect(activity) {
        val original = activity?.requestedOrientation ?: ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
        onDispose {
            activity?.requestedOrientation = original
        }
    }

    val copiedToast = stringResource(R.string.markdown_table_copied_toast)
    val borderColor = MaterialTheme.colorScheme.outlineVariant
    val headerBg = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.7f)
    val textColor = ChatColors.primaryText

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(
            usePlatformDefaultWidth = false,
            decorFitsSystemWindows = false,
        ),
    ) {
        Surface(
            modifier = Modifier.fillMaxSize(),
            color = ChatColors.background,
        ) {
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .statusBarsPadding()
                    .navigationBarsPadding(),
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 8.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    IconButton(onClick = onDismiss) {
                        Icon(
                            Icons.Default.Close,
                            contentDescription = stringResource(R.string.nm_table_close),
                            tint = textColor,
                        )
                    }
                    Text(
                        text = stringResource(R.string.nm_table_fullscreen_title),
                        fontSize = 16.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = textColor,
                    )
                    Spacer(Modifier.width(6.dp))
                    Text(
                        text = "${allRows.size} × $colCount",
                        fontSize = 12.sp,
                        color = ChatColors.secondaryText,
                    )
                    Spacer(Modifier.weight(1f))
                    if (activity != null) {
                        IconButton(
                            onClick = {
                                landscape = !landscape
                                activity.requestedOrientation = if (landscape) {
                                    ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                                } else {
                                    ActivityInfo.SCREEN_ORIENTATION_PORTRAIT
                                }
                            },
                        ) {
                            Icon(
                                Icons.Outlined.ScreenRotation,
                                contentDescription = stringResource(
                                    if (landscape) R.string.nm_table_portrait else R.string.nm_table_landscape,
                                ),
                                tint = textColor,
                            )
                        }
                    }
                    if (rawMarkdown.isNotBlank()) {
                        IconButton(
                            onClick = {
                                val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                cm.setPrimaryClip(ClipData.newPlainText("table", rawMarkdown))
                                Toast.makeText(context, copiedToast, Toast.LENGTH_SHORT).show()
                            },
                        ) {
                            Icon(
                                Icons.Outlined.ContentCopy,
                                contentDescription = stringResource(R.string.nm_table_copy),
                                tint = textColor,
                                modifier = Modifier.size(20.dp),
                            )
                        }
                    }
                }
                HorizontalDivider(color = borderColor)

                BoxWithConstraints(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .padding(12.dp),
                ) {
                    val density = LocalDensity.current
                    val viewportWidthPx = with(density) { maxWidth.toPx() }.toInt().coerceAtLeast(1)
                    val lineStrokePx = with(density) { 1.dp.toPx() }
                    val hScroll = rememberScrollState()
                    val vScroll = rememberScrollState()

                    SelectionContainer {
                        Box(
                            modifier = Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .border(1.dp, borderColor, RoundedCornerShape(8.dp))
                                .verticalScroll(vScroll)
                                .horizontalScroll(hScroll),
                        ) {
                            Layout(
                                content = {
                                    for ((rowIndex, cells) in allRows.withIndex()) {
                                        val isHeader = rowIndex == 0 && headers.isNotEmpty()
                                        val isLastRow = rowIndex == allRows.size - 1
                                        for (colIndex in 0 until colCount) {
                                            val isLastCol = colIndex == colCount - 1
                                            Box(
                                                modifier = Modifier
                                                    .then(if (isHeader) Modifier.background(headerBg) else Modifier)
                                                    .drawBehind {
                                                        if (!isLastCol) {
                                                            drawLine(
                                                                color = borderColor,
                                                                start = Offset(size.width - lineStrokePx / 2, 0f),
                                                                end = Offset(size.width - lineStrokePx / 2, size.height),
                                                                strokeWidth = lineStrokePx,
                                                            )
                                                        }
                                                        if (!isLastRow) {
                                                            drawLine(
                                                                color = borderColor,
                                                                start = Offset(0f, size.height - lineStrokePx / 2),
                                                                end = Offset(size.width, size.height - lineStrokePx / 2),
                                                                strokeWidth = lineStrokePx,
                                                            )
                                                        }
                                                    }
                                                    .padding(horizontal = 12.dp, vertical = 10.dp),
                                                contentAlignment = Alignment.CenterStart,
                                            ) {
                                                Text(
                                                    text = cells.getOrElse(colIndex) { "" },
                                                    fontSize = 14.sp,
                                                    lineHeight = 20.sp,
                                                    fontWeight = if (isHeader) FontWeight.SemiBold else FontWeight.Normal,
                                                    color = textColor,
                                                )
                                            }
                                        }
                                    }
                                },
                            ) { measurables, _ ->
                                val rowCount = allRows.size
                                val maxCellWidth = (viewportWidthPx * 4).coerceAtLeast(1)
                                val colWidths = IntArray(colCount)
                                for (rowIdx in 0 until rowCount) {
                                    for (colIdx in 0 until colCount) {
                                        val idx = rowIdx * colCount + colIdx
                                        if (idx < measurables.size) {
                                            val w = measurables[idx].maxIntrinsicWidth(0).coerceIn(0, maxCellWidth)
                                            colWidths[colIdx] = maxOf(colWidths[colIdx], w)
                                        }
                                    }
                                }
                                val naturalWidth = colWidths.sum()
                                if (naturalWidth < viewportWidthPx && colCount > 0) {
                                    colWidths[colCount - 1] += viewportWidthPx - naturalWidth
                                }
                                val rowHeights = IntArray(rowCount)
                                val placeables = Array(rowCount) { rowIdx ->
                                    Array(colCount) { colIdx ->
                                        val idx = rowIdx * colCount + colIdx
                                        val colW = colWidths[colIdx].coerceIn(0, maxCellWidth)
                                        val p = measurables[idx].measure(Constraints.fixedWidth(colW))
                                        rowHeights[rowIdx] = maxOf(rowHeights[rowIdx], p.height)
                                        p
                                    }
                                }
                                val totalWidth = colWidths.sum()
                                val totalHeight = rowHeights.sum()
                                layout(totalWidth, totalHeight) {
                                    var y = 0
                                    for (rowIdx in 0 until rowCount) {
                                        var x = 0
                                        for (colIdx in 0 until colCount) {
                                            val p = placeables[rowIdx][colIdx]
                                            p.place(x, y + (rowHeights[rowIdx] - p.height) / 2)
                                            x += colWidths[colIdx]
                                        }
                                        y += rowHeights[rowIdx]
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

private tailrec fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}
