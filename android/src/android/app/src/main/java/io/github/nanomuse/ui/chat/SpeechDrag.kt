package io.github.nanomuse.ui.chat

/**
 * The host already excludes the measured header (including status bar and notices).
 * Zero is the resting position above the footer. A positive offset would cover it.
 */
internal fun speechDragLimit(
    hostHeightPx: Int,
    bottomReservePx: Int,
    capsuleHeightPx: Int,
    marginPx: Int,
): Float = -(hostHeightPx - bottomReservePx - capsuleHeightPx - marginPx).coerceAtLeast(0).toFloat()

internal fun clampSpeechDrag(offset: Float, limit: Float): Float =
    if (offset.isFinite()) offset.coerceIn(limit, 0f) else 0f
